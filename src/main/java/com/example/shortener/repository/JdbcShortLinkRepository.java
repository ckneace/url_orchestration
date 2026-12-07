package com.example.shortener.repository;

import com.example.shortener.model.DailyRedirectCount;
import com.example.shortener.model.RedirectResult;
import com.example.shortener.model.ShortLink;
import com.example.shortener.model.ShortLinkAnalyticsResponse;
import java.sql.SQLException;
import java.time.Instant;
import java.time.LocalDate;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.ArrayList;
import java.util.List;
import java.util.Objects;
import java.util.Optional;
import java.util.function.Function;
import java.util.function.Predicate;
import java.util.function.Supplier;
import org.springframework.dao.DataAccessException;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.support.JdbcTransactionManager;
import org.springframework.stereotype.Repository;
import org.springframework.transaction.TransactionDefinition;
import org.springframework.transaction.TransactionException;
import org.springframework.transaction.support.TransactionTemplate;

@Repository
public class JdbcShortLinkRepository implements ShortLinkRepository, ExpirationRepository {
    private final JdbcTemplate jdbc;
    private final TransactionTemplate transaction;

    public JdbcShortLinkRepository(JdbcTemplate jdbc) {
        this.jdbc = jdbc;
        this.transaction = new TransactionTemplate(new JdbcTransactionManager(jdbc.getDataSource()));
        transaction.setIsolationLevel(TransactionDefinition.ISOLATION_READ_COMMITTED);
        transaction.setPropagationBehavior(TransactionDefinition.PROPAGATION_REQUIRES_NEW);
    }

    @Override
    public boolean insert(String code, String destination) {
        return withStorageErrors(() -> jdbc.update("""
                INSERT INTO public.short_links (code, destination) VALUES (?, ?)
                ON CONFLICT (code) DO NOTHING
                """, code, destination) == 1);
    }

    @Override
    public Optional<String> incrementAndGetDestination(String code) {
        return withStorageErrors(() -> jdbc.query("""
                UPDATE public.short_links SET redirect_count = redirect_count + 1
                WHERE code = ? RETURNING destination
                """, (row, index) -> row.getString("destination"), code).stream().findFirst());
    }

    @Override
    public boolean updateExpiration(String code, Instant expiresAt) {
        return inTransaction(() -> {
            if (!lockParent(code)) {
                return false;
            }
            if (expiresAt == null) {
                jdbc.update("DELETE FROM public.short_link_expirations WHERE code = ?", code);
            } else {
                jdbc.update("""
                        INSERT INTO public.short_link_expirations (code, expires_at) VALUES (?, ?)
                        ON CONFLICT (code) DO UPDATE SET expires_at = EXCLUDED.expires_at
                        """, code, expiresAt.atOffset(ZoneOffset.UTC));
            }
            return true;
        });
    }

    @Override
    public RedirectResult evaluateRedirect(String code, Predicate<Instant> isExpired) {
        return withLockedExpiration(code, expiry -> isExpired.test(expiry)
                ? new RedirectResult(RedirectResult.Status.EXPIRED, null)
                : incrementLiveRedirect(code));
    }

    @Override
    public RedirectResult evaluateRedirectWithDay(String code, Function<Instant, LocalDate> liveDate) {
        return withLockedExpiration(code, expiry -> {
            LocalDate date = liveDate.apply(expiry);
            if (date == null) {
                return new RedirectResult(RedirectResult.Status.EXPIRED, null);
            }
            RedirectResult result = incrementLiveRedirect(code);
            int updated = jdbc.update("""
                    INSERT INTO public.short_link_daily_redirects AS daily (code, redirect_date, redirect_count)
                    VALUES (?, ?, 1)
                    ON CONFLICT (code, redirect_date) DO UPDATE
                    SET redirect_count = daily.redirect_count + 1
                    """, code, date);
            if (updated != 1) {
                throw new IllegalStateException("Daily redirect increment affected an unexpected number of rows");
            }
            return result;
        });
    }

    private RedirectResult incrementLiveRedirect(String code) {
        String destination = incrementAndGetDestination(code).orElseThrow();
        return new RedirectResult(RedirectResult.Status.LIVE, destination);
    }

    private RedirectResult withLockedExpiration(String code, Function<Instant, RedirectResult> operation) {
        return inTransaction(() -> {
            if (!lockParent(code)) {
                return new RedirectResult(RedirectResult.Status.MISSING, null);
            }
            // This separate READ COMMITTED statement sees changes by the previous lock holder.
            Instant expiry = jdbc.query("SELECT expires_at FROM public.short_link_expirations WHERE code = ?",
                    (row, index) -> row.getObject("expires_at", OffsetDateTime.class).toInstant(), code)
                    .stream().findFirst().orElse(null);
            return operation.apply(expiry);
        });
    }

    private boolean lockParent(String code) {
        return !jdbc.query("SELECT code FROM public.short_links WHERE code = ? FOR UPDATE",
                (row, index) -> row.getString("code"), code).isEmpty();
    }

    @Override
    public Optional<ShortLink> find(String code) {
        return jdbc.query("""
                SELECT code, destination, redirect_count FROM public.short_links WHERE code = ?
                """, (row, index) -> new ShortLink(row.getString("code"), row.getString("destination"),
                row.getLong("redirect_count")), code).stream().findFirst();
    }

    @Override
    public Optional<ShortLinkAnalyticsResponse> findAnalytics(String code, LocalDate firstDay, LocalDate lastDay) {
        return withStorageErrors(() -> jdbc.query("""
                SELECT link.code, link.redirect_count AS lifetime_count,
                       daily.redirect_date, daily.redirect_count AS daily_count
                FROM public.short_links AS link
                LEFT JOIN public.short_link_daily_redirects AS daily
                    ON daily.code = link.code AND daily.redirect_date BETWEEN ? AND ?
                WHERE link.code = ?
                """, rows -> {
            if (!rows.next()) {
                return Optional.empty();
            }
            String foundCode = rows.getString("code");
            long lifetimeCount = rows.getLong("lifetime_count");
            List<DailyRedirectCount> days = new ArrayList<>();
            do {
                LocalDate date = rows.getObject("redirect_date", LocalDate.class);
                if (date != null) {
                    days.add(new DailyRedirectCount(date, rows.getLong("daily_count")));
                }
            } while (rows.next());
            return Optional.of(new ShortLinkAnalyticsResponse(foundCode, lifetimeCount, List.copyOf(days)));
        }, firstDay, lastDay, code));
    }

    private <T> T inTransaction(Supplier<T> operation) {
        return withStorageErrors(() -> Objects.requireNonNull(transaction.execute(status -> operation.get())));
    }

    private static <T> T withStorageErrors(Supplier<T> operation) {
        try {
            return operation.get();
        } catch (DataAccessException | TransactionException exception) {
            for (Throwable cause = exception.getCause(); cause != null; cause = cause.getCause()) {
                if (cause instanceof SQLException sql && "55P03".equals(sql.getSQLState())) {
                    throw new StorageBusyException(exception);
                }
            }
            throw exception;
        }
    }
}
