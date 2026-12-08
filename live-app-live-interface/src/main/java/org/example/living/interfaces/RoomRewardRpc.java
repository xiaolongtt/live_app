package org.example.living.interfaces;

import org.example.living.dto.RoomRewardModels.Activity;
import org.example.living.dto.RoomRewardModels.PublishRequest;
import org.example.living.dto.RoomRewardModels.Wallet;

import java.util.List;

public interface RoomRewardRpc {

    String publish(long userId, PublishRequest request) throws RoomRewardException;

    void joinLuckyBag(long userId, String activityId) throws RoomRewardException;

    int claimRedPacket(long userId, String activityId) throws RoomRewardException;

    List<Activity> list(long userId, int roomId) throws RoomRewardException;

    Activity get(long userId, String activityId) throws RoomRewardException;

    Wallet wallet(long userId, int page) throws RoomRewardException;
}
