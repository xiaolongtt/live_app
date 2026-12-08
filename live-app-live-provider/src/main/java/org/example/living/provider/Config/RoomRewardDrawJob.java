package org.example.living.provider.Config;

import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.example.living.provider.Service.impl.RoomRewardService;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;

@Component
@RequiredArgsConstructor
@Slf4j
public class RoomRewardDrawJob {

    private final RoomRewardService rewardService;

    @Scheduled(fixedDelay = 1000)
    public void drawDueLuckyBags() {
        for (String activityId : rewardService.dueLuckyBags()) {
            try {
                rewardService.drawLuckyBag(activityId);
            } catch (RuntimeException ex) {
                log.error("福袋开奖失败，activityId={}", activityId, ex);
            }
        }
    }
}
