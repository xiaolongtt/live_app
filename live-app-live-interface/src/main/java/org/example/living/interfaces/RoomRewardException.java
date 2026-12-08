package org.example.living.interfaces;

/** 可以向活动参与者返回的业务错误。 */
public class RoomRewardException extends RuntimeException {

    public RoomRewardException(String message) {
        super(message);
    }
}
