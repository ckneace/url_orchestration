package com.example.shortener.service;

import static java.util.concurrent.TimeUnit.MILLISECONDS;
import static java.util.concurrent.TimeUnit.SECONDS;
import static org.assertj.core.api.Assertions.assertThat;

import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.atomic.AtomicLong;
import org.junit.jupiter.api.Test;

class RateLimiterTest {
    private final AtomicLong clock = new AtomicLong();

    @Test
    void enforcesSeparateBurstsAndRoundsRetryUpUntilRefill() {
        RateLimiter limiter = new RateLimiter(2, 30, 1, 15, 10, 10, clock::get);
        String firstPeer = "192.0.2.1";
        String secondPeer = "192.0.2.2";

        assertThat(limiter.tryAcquire(firstPeer, true)).isZero();
        assertThat(limiter.tryAcquire(firstPeer, true)).isZero();
        assertThat(limiter.tryAcquire(firstPeer, true)).isEqualTo(2);
        assertThat(limiter.tryAcquire(firstPeer, false)).isZero();
        assertThat(limiter.tryAcquire(firstPeer, false)).isEqualTo(4);
        assertThat(limiter.tryAcquire(secondPeer, true)).isZero();
        assertThat(limiter.tryAcquire(secondPeer, false)).isZero();

        clock.set(MILLISECONDS.toNanos(1250));
        assertThat(limiter.tryAcquire(firstPeer, true)).isEqualTo(1);
        clock.set(SECONDS.toNanos(2));
        assertThat(limiter.tryAcquire(firstPeer, true)).isZero();
        assertThat(limiter.tryAcquire(firstPeer, true)).isEqualTo(2);
        assertThat(limiter.tryAcquire(firstPeer, false)).isEqualTo(2);
        clock.set(SECONDS.toNanos(4));
        assertThat(limiter.tryAcquire(firstPeer, false)).isZero();
    }

    @Test
    void onlyOneConcurrentClaimGetsTheLastToken() throws Exception {
        int contenders = 8;
        RateLimiter limiter = new RateLimiter(1, 60, 1, 60, 10, 10, clock::get);
        CountDownLatch ready = new CountDownLatch(contenders);
        CountDownLatch start = new CountDownLatch(1);
        ExecutorService pool = Executors.newFixedThreadPool(contenders);
        try {
            List<Future<Long>> claims = new ArrayList<>();
            for (int index = 0; index < contenders; index++) {
                claims.add(pool.submit(() -> {
                    ready.countDown();
                    if (!start.await(5, SECONDS)) {
                        throw new IllegalStateException("Concurrent claims did not start");
                    }
                    return limiter.tryAcquire("192.0.2.1", true);
                }));
            }
            assertThat(ready.await(5, SECONDS)).isTrue();
            start.countDown();
            List<Long> outcomes = new ArrayList<>();
            for (Future<Long> claim : claims) {
                outcomes.add(claim.get(5, SECONDS));
            }
            assertThat(outcomes).containsOnly(0L, 1L);
            assertThat(outcomes.stream().filter(result -> result == 0L).count()).isEqualTo(1);
            System.out.printf("Limiter concurrency: %d claims for one token with the clock held fixed%n", contenders);
        } finally {
            pool.shutdownNow();
        }
    }

    @Test
    void fullTableRetainsExistingLimitsUntilAnEntryIsIdleAndFull() {
        RateLimiter limiter = new RateLimiter(1, 12, 1, 60, 1, 2, clock::get);
        String existing = "192.0.2.1";
        String newcomer = "192.0.2.2";

        assertThat(limiter.tryAcquire(existing, true)).isZero();
        assertThat(limiter.tryAcquire(newcomer, true)).isEqualTo(5);
        assertThat(limiter.tryAcquire(existing, true)).isEqualTo(5);

        clock.set(SECONDS.toNanos(3));
        assertThat(limiter.tryAcquire(newcomer, true)).isEqualTo(2);
        clock.set(SECONDS.toNanos(5));
        assertThat(limiter.tryAcquire(newcomer, true)).isZero();
        assertThat(limiter.tryAcquire(existing, true)).isEqualTo(5);
    }
}
