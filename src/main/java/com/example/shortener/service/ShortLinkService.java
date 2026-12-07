package com.example.shortener.service;

import com.example.shortener.model.RedirectResult;
import com.example.shortener.model.ShortLink;
import com.example.shortener.repository.ExpirationRepository;
import com.example.shortener.repository.ShortLinkRepository;
import java.net.URI;
import java.net.URISyntaxException;
import java.nio.charset.StandardCharsets;
import java.time.Clock;
import java.time.Instant;
import java.util.Optional;
import java.util.function.Supplier;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.stereotype.Service;

@Service
public class ShortLinkService {
    private static final int MAX_DESTINATION_BYTES = 2_048;
    private static final int MAX_INSERT_ATTEMPTS = 5;

    private final ShortLinkRepository repository;
    private final Supplier<String> codes;
    private final ExpirationRepository expirations;
    private final Clock clock;

    public ShortLinkService(ShortLinkRepository repository, Base62CodeGenerator codes) {
        this(repository, (Supplier<String>) codes);
    }

    public ShortLinkService(ShortLinkRepository repository, Supplier<String> codes) {
        this(repository, codes, null, Clock.systemUTC());
    }

    @Autowired
    public ShortLinkService(ShortLinkRepository repository, Supplier<String> codes,
                            ExpirationRepository expirations, Clock clock) {
        this.repository = repository;
        this.codes = codes;
        this.expirations = expirations;
        this.clock = clock;
    }

    public ShortLink create(String destination) {
        if (destination == null || destination.length() > MAX_DESTINATION_BYTES
                || !StandardCharsets.UTF_8.newEncoder().canEncode(destination)
                || destination.getBytes(StandardCharsets.UTF_8).length > MAX_DESTINATION_BYTES
                || httpUri(destination) == null) {
            throw new InvalidDestinationException();
        }
        for (int attempt = 0; attempt < MAX_INSERT_ATTEMPTS; attempt++) {
            String code = codes.get();
            if (repository.insert(code, destination)) {
                return new ShortLink(code, destination, 0);
            }
        }
        throw new CodeCollisionExhaustedException();
    }

    public Optional<String> redirect(String code) {
        return Optional.ofNullable(evaluateRedirect(code).destination());
    }

    public RedirectResult evaluateRedirect(String code) {
        if (expirations == null) {
            return repository.incrementAndGetDestination(code)
                    .map(destination -> new RedirectResult(RedirectResult.Status.LIVE, destination))
                    .orElseGet(() -> new RedirectResult(RedirectResult.Status.MISSING, null));
        }
        return expirations.evaluateRedirect(code, expiresAt -> {
            Instant now = clock.instant();
            return expiresAt != null && !now.isBefore(expiresAt);
        });
    }

    public boolean updateExpiration(String code, Instant expiresAt) {
        if (expirations == null) {
            throw new IllegalStateException("Expiration repository is not configured");
        }
        return expirations.updateExpiration(code, expiresAt);
    }

    public Optional<ShortLink> analytics(String code) {
        return repository.find(code);
    }

    public static URI httpUri(String value) {
        try {
            URI uri = new URI(value);
            if (uri.getHost() != null && uri.getRawUserInfo() == null
                    && ("http".equalsIgnoreCase(uri.getScheme()) || "https".equalsIgnoreCase(uri.getScheme()))) {
                return uri;
            }
        } catch (URISyntaxException ignored) {
            // The exception message may contain the submitted destination.
        }
        return null;
    }

    public static final class InvalidDestinationException extends RuntimeException {}

    public static final class CodeCollisionExhaustedException extends RuntimeException {}
}
