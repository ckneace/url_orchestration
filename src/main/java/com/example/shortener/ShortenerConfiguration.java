package com.example.shortener;

import com.zaxxer.hikari.HikariDataSource;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.autoconfigure.jdbc.DataSourceProperties;
import org.springframework.boot.context.properties.EnableConfigurationProperties;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

@Configuration(proxyBeanMethods = false)
@EnableConfigurationProperties(DataSourceProperties.class)
public class ShortenerConfiguration {
    private final DataSourceProperties properties;
    private final int lockTimeoutMs;

    public ShortenerConfiguration(DataSourceProperties properties,
                                  @Value("${shortener.lock-timeout-ms}") int lockTimeoutMs) {
        if (lockTimeoutMs <= 0) {
            throw new IllegalArgumentException("SHORTENER_LOCK_TIMEOUT_MS must be positive");
        }
        this.properties = properties;
        this.lockTimeoutMs = lockTimeoutMs;
    }

    @Bean
    public HikariDataSource dataSource() {
        HikariDataSource pool = properties.initializeDataSourceBuilder()
                .type(HikariDataSource.class)
                .build();
        pool.setAutoCommit(true);
        pool.setConnectionTimeout(2_000);
        // PostgreSQL applies this timeout separately to each lock acquisition.
        pool.setConnectionInitSql("SET lock_timeout = " + lockTimeoutMs);
        return pool;
    }
}
