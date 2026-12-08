-- Apply to the same MySQL database as t_living_room.
CREATE TABLE IF NOT EXISTS t_room_reward_activity (
    id CHAR(32) NOT NULL,
    room_id INT NOT NULL,
    anchor_id BIGINT NOT NULL,
    activity_type VARCHAR(16) NOT NULL,
    total_points INT NOT NULL,
    shares INT NOT NULL,
    remaining_points INT NOT NULL,
    remaining_shares INT NOT NULL,
    ends_at BIGINT NOT NULL,
    created_at BIGINT NOT NULL,
    finished_at BIGINT NULL,
    PRIMARY KEY (id),
    KEY idx_room_created (room_id, created_at, id),
    KEY idx_due_draw (activity_type, finished_at, ends_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS t_room_reward_entry (
    activity_id CHAR(32) NOT NULL,
    user_id BIGINT NOT NULL,
    entered_at BIGINT NOT NULL,
    points INT NOT NULL DEFAULT 0,
    awarded_at BIGINT NULL,
    PRIMARY KEY (activity_id, user_id),
    KEY idx_user_award (user_id, awarded_at, activity_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS t_room_reward_balance (
    user_id BIGINT NOT NULL,
    balance BIGINT NOT NULL,
    PRIMARY KEY (user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
