package com.example.shortener.service;

import java.util.HashMap;
import java.util.Iterator;
import java.util.Map;
import java.util.concurrent.TimeUnit;
import java.util.function.LongSupplier;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

@Component
public class RateLimiter {
    private static final long NANOS_PER_SECOND = TimeUnit.SECONDS.toNanos(1);
    private static final long NANOS_PER_MINUTE = TimeUnit.MINUTES.toNanos(1);

    private final Map<String, Client> clients = new HashMap<>();
    private final LongSupplier clock;
    private final int createBurst;
    private final int createRefill;
    private final int readBurst;
    private final int readRefill;
    private final int maxClients;
    private final long idleNanos;

    @Autowired
    public RateLimiter(@Value("${shortener.create-burst}") int createBurst,
                       @Value("${shortener.create-refill-per-minute}") int createRefill,
                       @Value("${shortener.read-burst}") int readBurst,
                       @Value("${shortener.read-refill-per-minute}") int readRefill,
                       @Value("${shortener.max-tracked-clients}") int maxClients,
                       @Value("${shortener.client-idle-seconds}") int idleSeconds) {
        this(createBurst, createRefill, readBurst, readRefill, maxClients, idleSeconds, System::nanoTime);
    }

    public RateLimiter(int createBurst, int createRefill, int readBurst, int readRefill,
                       int maxClients, int idleSeconds, LongSupplier clock) {
        if (createBurst <= 0 || createRefill <= 0 || readBurst <= 0 || readRefill <= 0
                || maxClients <= 0 || idleSeconds <= 0) {
            throw new IllegalArgumentException("Rate limit settings must be positive");
        }
        this.createBurst = createBurst;
        this.createRefill = createRefill;
        this.readBurst = readBurst;
        this.readRefill = readRefill;
        this.maxClients = maxClients;
        this.idleNanos = TimeUnit.SECONDS.toNanos(idleSeconds);
        this.clock = clock;
    }

    /** Returns zero for an accepted attempt or the Retry-After delay in whole seconds. */
    public synchronized long tryAcquire(String peer, boolean creation) {
        long now = clock.getAsLong();
        Client client = clients.get(peer);
        if (client == null) {
            if (clients.size() == maxClients) {
                long wait = reclaimIdleClients(now);
                if (clients.size() == maxClients) {
                    return retryAfter(wait);
                }
            }
            client = new Client(createBurst, readBurst, now);
            clients.put(peer, client);
        }
        client.refill(now);
        client.lastAttempt = now;
        double tokens = creation ? client.createTokens : client.readTokens;
        if (tokens < 1) {
            return retryAfter(nanosToRefill(1 - tokens, creation ? createRefill : readRefill));
        }
        if (creation) {
            client.createTokens--;
        } else {
            client.readTokens--;
        }
        return 0;
    }

    // ponytail: scan the bounded table only when a new peer needs a slot.
    private long reclaimIdleClients(long now) {
        long earliest = Long.MAX_VALUE;
        Iterator<Client> iterator = clients.values().iterator();
        while (iterator.hasNext()) {
            Client client = iterator.next();
            client.refill(now);
            long wait = Math.max(idleNanos - (now - client.lastAttempt), Math.max(
                    nanosToRefill(createBurst - client.createTokens, createRefill),
                    nanosToRefill(readBurst - client.readTokens, readRefill)));
            if (wait <= 0) {
                iterator.remove();
            } else {
                earliest = Math.min(earliest, wait);
            }
        }
        return earliest;
    }

    private static long nanosToRefill(double tokens, int refillPerMinute) {
        return (long) Math.ceil(tokens * NANOS_PER_MINUTE / refillPerMinute);
    }

    private static long retryAfter(long nanos) {
        return Math.max(1, Math.ceilDiv(nanos, NANOS_PER_SECOND));
    }

    private final class Client {
        private double createTokens;
        private double readTokens;
        private long lastRefill;
        private long lastAttempt;

        private Client(int createTokens, int readTokens, long now) {
            this.createTokens = createTokens;
            this.readTokens = readTokens;
            this.lastRefill = now;
            this.lastAttempt = now;
        }

        private void refill(long now) {
            double elapsedMinutes = (double) (now - lastRefill) / NANOS_PER_MINUTE;
            createTokens = Math.min(createBurst, createTokens + elapsedMinutes * createRefill);
            readTokens = Math.min(readBurst, readTokens + elapsedMinutes * readRefill);
            lastRefill = now;
        }
    }
}
