package com.example.shortener.repository;

import com.example.shortener.model.ShortLink;
import java.util.Optional;

public interface ShortLinkRepository {
    boolean insert(String code, String destination);

    Optional<String> incrementAndGetDestination(String code);

    Optional<ShortLink> find(String code);

    final class StorageBusyException extends RuntimeException {
        public StorageBusyException(Throwable cause) {
            super(cause);
        }
    }
}
