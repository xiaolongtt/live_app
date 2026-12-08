package org.example.living.provider.Rpc;

import lombok.RequiredArgsConstructor;
import org.apache.dubbo.config.annotation.DubboService;
import org.example.living.dto.RoomRewardModels.Activity;
import org.example.living.dto.RoomRewardModels.PublishRequest;
import org.example.living.dto.RoomRewardModels.Wallet;
import org.example.living.interfaces.RoomRewardRpc;
import org.example.living.provider.Service.impl.RoomRewardService;

import java.util.List;

@DubboService
@RequiredArgsConstructor
public class RoomRewardRpcImpl implements RoomRewardRpc {

    private final RoomRewardService rewardService;

    @Override
    public String publish(long userId, PublishRequest request) {
        return rewardService.publish(userId, request);
    }

    @Override
    public void joinLuckyBag(long userId, String activityId) {
        rewardService.joinLuckyBag(userId, activityId);
    }

    @Override
    public int claimRedPacket(long userId, String activityId) {
        return rewardService.claimRedPacket(userId, activityId);
    }

    @Override
    public List<Activity> list(long userId, int roomId) {
        return rewardService.list(userId, roomId);
    }

    @Override
    public Activity get(long userId, String activityId) {
        return rewardService.get(userId, activityId);
    }

    @Override
    public Wallet wallet(long userId, int page) {
        return rewardService.wallet(userId, page);
    }
}
