package com.example.shortener.repository;

import com.example.shortener.model.ShortLink;
import com.example.shortener.model.ShortLinkAnalyticsResponse;
import java.time.LocalDate;
import java.util.List;
import java.util.Optional;

public interface ShortLinkRepository {
    boolean insert(String code, String destination);

    Optional<String> incrementAndGetDestination(String code);

    Optional<ShortLink> find(String code);

    /** Read the lifetime count and existing buckets within the inclusive date range. */
    default Optional<ShortLinkAnalyticsResponse> findAnalytics(String code, LocalDate firstDay, LocalDate lastDay) {
        return find(code).map(link -> new ShortLinkAnalyticsResponse(link.code(), link.redirectCount(), List.of()));
    }

    final class StorageBusyException extends RuntimeException {
        public StorageBusyException(Throwable cause) {
            super(cause);
        }
    }
}
