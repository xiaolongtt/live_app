package org.example.living.provider;

import org.apache.dubbo.config.spring.context.annotation.EnableDubbo;
import org.mybatis.spring.annotation.MapperScan;
import org.springframework.boot.SpringApplication;
import org.springframework.boot.WebApplicationType;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.scheduling.annotation.EnableScheduling;

import java.util.Map;

@SpringBootApplication
@EnableDubbo
@EnableScheduling
@MapperScan("org.example.living.provider.Dao.Mapper")
public class LivingRoomProviderApplication {

    public static void main(String[] args) {
        SpringApplication application = new SpringApplication(LivingRoomProviderApplication.class);
        application.setWebApplicationType(WebApplicationType.NONE);
        application.setDefaultProperties(Map.of(
                "spring.application.name", "qiyu-live-living-provider",
                "dubbo.application.name", "${spring.application.name}"));
        application.run(args);
    }
}
