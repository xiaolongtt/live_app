package com.example.liveappaccountprovider;

import org.apache.dubbo.config.spring.context.annotation.EnableDubbo;
import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;

@SpringBootApplication
@EnableDubbo
public class LiveAppAccountProviderApplication {

    public static void main(String[] args) {
        SpringApplication.run(LiveAppAccountProviderApplication.class, args);
    }

}
