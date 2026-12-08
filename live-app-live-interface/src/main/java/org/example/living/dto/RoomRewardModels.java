package org.example.living.dto;

import lombok.AllArgsConstructor;
import lombok.Data;
import lombok.NoArgsConstructor;

import java.io.Serializable;
import java.util.List;

public final class RoomRewardModels {

    private RoomRewardModels() {
    }

    public enum Type {
        LUCKY_BAG, RED_PACKET
    }

    public enum Status {
        OPEN, PENDING_DRAW, FINISHED, EXPIRED
    }

    @Data
    public static class PublishRequest implements Serializable {
        private Integer roomId;
        private Type type;
        private Integer totalPoints;
        private Integer shares;
        private Integer durationSeconds;
    }

    @Data
    public static class Activity implements Serializable {
        private String id;
        private Integer roomId;
        private Long anchorId;
        private Type type;
        private Status status;
        private int totalPoints;
        private int shares;
        private int remainingPoints;
        private int remainingShares;
        private long endsAt;
        private Long finishedAt;
        private boolean participated;
        private Integer awardedPoints;
    }

    @Data
    public static class Award implements Serializable {
        private String activityId;
        private int roomId;
        private Type type;
        private int points;
        private long awardedAt;
    }

    @Data
    @NoArgsConstructor
    @AllArgsConstructor
    public static class Wallet implements Serializable {
        private long balance;
        private List<Award> records;
        private boolean hasNext;
    }
}
