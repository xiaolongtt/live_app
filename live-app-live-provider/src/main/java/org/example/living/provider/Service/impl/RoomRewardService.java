package org.example.living.provider.Service.impl;

import com.baomidou.mybatisplus.core.toolkit.Wrappers;
import lombok.RequiredArgsConstructor;
import org.example.live.common.interfaces.Enum.CommonStatusEnum;
import org.example.living.dto.RoomRewardModels.Activity;
import org.example.living.dto.RoomRewardModels.Award;
import org.example.living.dto.RoomRewardModels.PublishRequest;
import org.example.living.dto.RoomRewardModels.Status;
import org.example.living.dto.RoomRewardModels.Type;
import org.example.living.dto.RoomRewardModels.Wallet;
import org.example.living.interfaces.RoomRewardException;
import org.example.living.provider.Dao.Mapper.LivingRoomMapper;
import org.example.living.provider.Dao.Po.LivingRoomPO;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.sql.ResultSet;
import java.sql.SQLException;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.TreeMap;
import java.util.UUID;
import java.util.concurrent.ThreadLocalRandom;

@Service
@RequiredArgsConstructor
public class RoomRewardService {

    private static final int PAGE_SIZE = 20;
    private static final String ACTIVITY_VIEW = """
            SELECT a.*, e.points AS entry_points
            FROM t_room_reward_activity a
            LEFT JOIN t_room_reward_entry e ON e.activity_id = a.id AND e.user_id = ?
            """;

    private final JdbcTemplate jdbc;
    private final LivingRoomMapper livingRoomMapper;

    @Transactional(rollbackFor = Exception.class)
    public String publish(long userId, PublishRequest request) {
        if (request == null || request.getRoomId() == null || request.getRoomId() <= 0
                || request.getType() == null || request.getTotalPoints() == null
                || request.getShares() == null || request.getShares() <= 0
                || request.getTotalPoints() < request.getShares()
                || request.getDurationSeconds() == null || request.getDurationSeconds() <= 0) {
            throw new RoomRewardException("请设置有效的房间、玩法、总积分、份数和活动时长，每份至少 1 积分");
        }
        LivingRoomPO room = livingRoomMapper.selectOne(Wrappers.<LivingRoomPO>lambdaQuery()
                .eq(LivingRoomPO::getId, request.getRoomId())
                .last("FOR UPDATE"));
        if (room == null || !Objects.equals(room.getStatus(), CommonStatusEnum.VALID_STATUS.getCode())) {
            throw new RoomRewardException("直播间正在关播或不存在");
        }
        if (!Objects.equals(room.getAnchorId(), userId)) {
            throw new RoomRewardException("只有本房间主播可以发放活动奖励");
        }

        long now = System.currentTimeMillis();
        String id = UUID.randomUUID().toString().replace("-", "");
        jdbc.update("""
                INSERT INTO t_room_reward_activity
                    (id, room_id, anchor_id, activity_type, total_points, shares,
                     remaining_points, remaining_shares, ends_at, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, id, room.getId(), userId, request.getType().name(), request.getTotalPoints(),
                request.getShares(), request.getTotalPoints(), request.getShares(),
                now + 1000L * request.getDurationSeconds(), now);
        return id;
    }

    @Transactional(rollbackFor = Exception.class)
    public void joinLuckyBag(long userId, String activityId) {
        Activity activity = lockActivity(activityId);
        requireViewer(activity, userId, Type.LUCKY_BAG);
        if (entryPoints(activityId, userId) != null) {
            return;
        }

        long now = System.currentTimeMillis();
        requireOpen(activity, now);
        jdbc.update("INSERT INTO t_room_reward_entry(activity_id, user_id, entered_at) VALUES (?, ?, ?)",
                activityId, userId, now);
    }

    @Transactional(rollbackFor = Exception.class)
    public int claimRedPacket(long userId, String activityId) {
        Activity activity = lockActivity(activityId);
        requireViewer(activity, userId, Type.RED_PACKET);
        Integer original = entryPoints(activityId, userId);
        if (original != null) {
            return original;
        }

        long now = System.currentTimeMillis();
        requireOpen(activity, now);
        int remainingShares = activity.getRemainingShares();
        int remainingPoints = activity.getRemainingPoints();
        int points = remainingPoints;
        if (remainingShares > 1) {
            long max = Math.min(2L * remainingPoints / remainingShares, remainingPoints - remainingShares + 1L);
            points = (int) ThreadLocalRandom.current().nextLong(1, max + 1);
        }

        jdbc.update("""
                INSERT INTO t_room_reward_entry(activity_id, user_id, entered_at, points, awarded_at)
                VALUES (?, ?, ?, ?, ?)
                """, activityId, userId, now, points, now);
        credit(userId, points);
        saveRemaining(activityId, remainingPoints - points, remainingShares - 1,
                remainingShares == 1 ? now : null);
        return points;
    }

    public List<String> dueLuckyBags() {
        return jdbc.queryForList("""
                SELECT id FROM t_room_reward_activity
                WHERE activity_type = 'LUCKY_BAG' AND finished_at IS NULL AND ends_at <= ?
                ORDER BY ends_at, id LIMIT 100
                """, String.class, System.currentTimeMillis());
    }

    @Transactional(rollbackFor = Exception.class)
    public void drawLuckyBag(String activityId) {
        Activity activity = lockActivity(activityId);
        long now = System.currentTimeMillis();
        if (activity.getType() != Type.LUCKY_BAG || activity.getFinishedAt() != null || now < activity.getEndsAt()) {
            return;
        }

        List<Long> winners = jdbc.queryForList("""
                SELECT user_id FROM t_room_reward_entry WHERE activity_id = ?
                ORDER BY RAND() LIMIT ?
                """, Long.class, activityId, activity.getShares());

        int perShare = activity.getTotalPoints() / activity.getShares();
        int remainder = activity.getTotalPoints() % activity.getShares();
        // 先随机分配名额，再按用户 ID 更新积分账户，让并发开奖以相同顺序加锁。
        Map<Long, Integer> awards = new TreeMap<>();
        int spent = 0;
        for (int i = 0; i < winners.size(); i++) {
            int points = perShare + (i < remainder ? 1 : 0);
            awards.put(winners.get(i), points);
            spent += points;
        }
        for (Map.Entry<Long, Integer> award : awards.entrySet()) {
            jdbc.update("""
                    UPDATE t_room_reward_entry SET points = ?, awarded_at = ?
                    WHERE activity_id = ? AND user_id = ?
                    """, award.getValue(), now, activityId, award.getKey());
            credit(award.getKey(), award.getValue());
        }
        saveRemaining(activityId, activity.getTotalPoints() - spent, activity.getShares() - winners.size(), now);
    }

    public List<Activity> list(long userId, int roomId) {
        if (roomId <= 0) {
            throw new RoomRewardException("房间 ID 无效");
        }
        return jdbc.query(ACTIVITY_VIEW + " WHERE a.room_id = ? ORDER BY a.created_at DESC, a.id DESC LIMIT 20",
                this::readView, userId, roomId);
    }

    public Activity get(long userId, String activityId) {
        return requireActivity(jdbc.query(ACTIVITY_VIEW + " WHERE a.id = ?", this::readView, userId, activityId));
    }

    @Transactional(readOnly = true)
    public Wallet wallet(long userId, int page) {
        if (page <= 0) {
            throw new RoomRewardException("页码应从 1 开始");
        }
        Long balance = jdbc.queryForObject("SELECT COALESCE((SELECT balance FROM t_room_reward_balance"
                + " WHERE user_id = ?), 0)", Long.class, userId);
        List<Award> records = jdbc.query("""
                SELECT e.activity_id, a.room_id, a.activity_type, e.points, e.awarded_at
                FROM t_room_reward_entry e JOIN t_room_reward_activity a ON a.id = e.activity_id
                WHERE e.user_id = ? AND e.awarded_at IS NOT NULL
                ORDER BY e.awarded_at DESC, e.activity_id DESC LIMIT ? OFFSET ?
                """, (rs, rowNum) -> {
            Award award = new Award();
            award.setActivityId(rs.getString("activity_id"));
            award.setRoomId(rs.getInt("room_id"));
            award.setType(Type.valueOf(rs.getString("activity_type")));
            award.setPoints(rs.getInt("points"));
            award.setAwardedAt(rs.getLong("awarded_at"));
            return award;
        }, userId, PAGE_SIZE + 1, (page - 1L) * PAGE_SIZE);
        boolean hasNext = records.size() > PAGE_SIZE;
        if (hasNext) {
            records.remove(PAGE_SIZE);
        }
        return new Wallet(balance, records, hasNext);
    }

    private Activity lockActivity(String id) {
        return requireActivity(jdbc.query("SELECT * FROM t_room_reward_activity WHERE id = ? FOR UPDATE",
                this::readActivity, id));
    }

    private Activity requireActivity(List<Activity> rows) {
        if (rows.isEmpty()) {
            throw new RoomRewardException("活动不存在");
        }
        return rows.get(0);
    }

    private void requireViewer(Activity activity, long userId, Type type) {
        if (activity.getType() != type) {
            throw new RoomRewardException("活动玩法与操作不匹配");
        }
        if (userId <= 0 || activity.getAnchorId().equals(userId)) {
            throw new RoomRewardException("活动仅向已登录观众开放");
        }
    }

    private void requireOpen(Activity activity, long now) {
        if (status(activity, now) != Status.OPEN) {
            throw new RoomRewardException("活动已截止或已领完");
        }
    }

    private Integer entryPoints(String activityId, long userId) {
        List<Integer> rows = jdbc.queryForList("SELECT points FROM t_room_reward_entry"
                + " WHERE activity_id = ? AND user_id = ?", Integer.class, activityId, userId);
        return rows.isEmpty() ? null : rows.get(0);
    }

    private void credit(long userId, int points) {
        jdbc.update("""
                INSERT INTO t_room_reward_balance(user_id, balance) VALUES (?, ?)
                ON DUPLICATE KEY UPDATE balance = balance + ?
                """, userId, points, points);
    }

    private void saveRemaining(String activityId, int points, int shares, Long finishedAt) {
        jdbc.update("""
                UPDATE t_room_reward_activity SET remaining_points = ?, remaining_shares = ?, finished_at = ?
                WHERE id = ?
                """, points, shares, finishedAt, activityId);
    }

    private Activity readView(ResultSet rs, int rowNum) throws SQLException {
        Activity activity = readActivity(rs, rowNum);
        Integer points = rs.getObject("entry_points", Integer.class);
        activity.setParticipated(points != null);
        if (points != null && points > 0) {
            activity.setAwardedPoints(points);
        }
        activity.setStatus(status(activity, System.currentTimeMillis()));
        return activity;
    }

    private Activity readActivity(ResultSet rs, int rowNum) throws SQLException {
        Activity activity = new Activity();
        activity.setId(rs.getString("id"));
        activity.setRoomId(rs.getInt("room_id"));
        activity.setAnchorId(rs.getLong("anchor_id"));
        activity.setType(Type.valueOf(rs.getString("activity_type")));
        activity.setTotalPoints(rs.getInt("total_points"));
        activity.setShares(rs.getInt("shares"));
        activity.setRemainingPoints(rs.getInt("remaining_points"));
        activity.setRemainingShares(rs.getInt("remaining_shares"));
        activity.setEndsAt(rs.getLong("ends_at"));
        activity.setFinishedAt(rs.getObject("finished_at", Long.class));
        return activity;
    }

    private Status status(Activity activity, long now) {
        if (activity.getFinishedAt() != null) {
            return Status.FINISHED;
        }
        if (now < activity.getEndsAt()) {
            return Status.OPEN;
        }
        return activity.getType() == Type.LUCKY_BAG ? Status.PENDING_DRAW : Status.EXPIRED;
    }
}
