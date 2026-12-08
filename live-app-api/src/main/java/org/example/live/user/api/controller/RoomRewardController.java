package org.example.live.user.api.controller;

import com.example.liveappaccountinterface.IAccountTokenRPC;
import org.apache.dubbo.config.annotation.DubboReference;
import org.example.live.common.interfaces.Vo.WebResponseVO;
import org.example.living.dto.RoomRewardModels.PublishRequest;
import org.example.living.interfaces.RoomRewardException;
import org.example.living.interfaces.RoomRewardRpc;
import org.springframework.web.bind.annotation.CookieValue;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

import java.util.Map;
import java.util.function.Function;

@RestController
@RequestMapping("/livingRoom/rewards")
public class RoomRewardController {

    @DubboReference
    private IAccountTokenRPC accountTokenRpc;

    @DubboReference(check = false, retries = 0)
    private RoomRewardRpc rewardRpc;

    @PostMapping
    public WebResponseVO publish(@CookieValue(name = "live_token", required = false) String token,
                                 @RequestBody PublishRequest request) {
        return withUser(token, userId -> Map.of("activityId", rewardRpc.publish(userId, request)));
    }

    @PostMapping("/{activityId}/join")
    public WebResponseVO joinLuckyBag(@CookieValue(name = "live_token", required = false) String token,
                                      @PathVariable("activityId") String activityId) {
        return withUser(token, userId -> {
            rewardRpc.joinLuckyBag(userId, activityId);
            return Map.of("participated", true);
        });
    }

    @PostMapping("/{activityId}/claim")
    public WebResponseVO claimRedPacket(@CookieValue(name = "live_token", required = false) String token,
                                        @PathVariable("activityId") String activityId) {
        return withUser(token, userId -> Map.of("points", rewardRpc.claimRedPacket(userId, activityId)));
    }

    @GetMapping
    public WebResponseVO list(@CookieValue(name = "live_token", required = false) String token,
                              @RequestParam("roomId") int roomId) {
        return withUser(token, userId -> rewardRpc.list(userId, roomId));
    }

    @GetMapping("/{activityId}")
    public WebResponseVO get(@CookieValue(name = "live_token", required = false) String token,
                             @PathVariable("activityId") String activityId) {
        return withUser(token, userId -> rewardRpc.get(userId, activityId));
    }

    @GetMapping("/wallet")
    public WebResponseVO wallet(@CookieValue(name = "live_token", required = false) String token,
                                @RequestParam(name = "page", defaultValue = "1") int page) {
        return withUser(token, userId -> rewardRpc.wallet(userId, page));
    }

    private WebResponseVO withUser(String token, Function<Long, Object> action) {
        if (token == null || token.isBlank()) {
            return WebResponseVO.bizError(401, "请先登录");
        }
        Long userId = accountTokenRpc.getUserIdByToken(token);
        if (userId == null || userId <= 0) {
            return WebResponseVO.bizError(401, "登录已失效");
        }
        try {
            return WebResponseVO.success(action.apply(userId));
        } catch (RoomRewardException ex) {
            return WebResponseVO.bizError(ex.getMessage());
        }
    }
}
