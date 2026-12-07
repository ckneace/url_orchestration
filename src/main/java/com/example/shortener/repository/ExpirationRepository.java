package com.example.shortener.repository;

import com.example.shortener.model.RedirectResult;
import java.time.Instant;
import java.time.LocalDate;
import java.util.function.Function;
import java.util.function.Predicate;

public interface ExpirationRepository {
    /** Set expiration, or clear it with null. Return false if the parent is missing. */
    boolean updateExpiration(String code, Instant expiresAt);

    /** Evaluate once under the parent lock, passing null for absent expiry, before any increment. */
    RedirectResult evaluateRedirect(String code, Predicate<Instant> isExpired);

    /** Evaluate under the parent lock. The callback returns the UTC bucket date, or null for an expired link. */
    default RedirectResult evaluateRedirectWithDay(String code, Function<Instant, LocalDate> liveDate) {
        return evaluateRedirect(code, expiry -> liveDate.apply(expiry) == null);
    }
}
