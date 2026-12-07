package com.example.shortener.repository;

import com.example.shortener.model.RedirectResult;
import com.example.shortener.model.ShortLink;
import java.sql.SQLException;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.Objects;
import java.util.Optional;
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
        return write(() -> jdbc.update("""
                INSERT INTO public.short_links (code, destination) VALUES (?, ?)
                ON CONFLICT (code) DO NOTHING
                """, code, destination) == 1);
    }

    @Override
    public Optional<String> incrementAndGetDestination(String code) {
        return write(() -> jdbc.query("""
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
        return inTransaction(() -> {
            if (!lockParent(code)) {
                return new RedirectResult(RedirectResult.Status.MISSING, null);
            }
            // This separate READ COMMITTED statement sees changes by the previous lock holder.
            Instant expiry = jdbc.query("SELECT expires_at FROM public.short_link_expirations WHERE code = ?",
                    (row, index) -> row.getObject("expires_at", OffsetDateTime.class).toInstant(), code)
                    .stream().findFirst().orElse(null);
            if (isExpired.test(expiry)) {
                return new RedirectResult(RedirectResult.Status.EXPIRED, null);
            }
            String destination = incrementAndGetDestination(code).orElseThrow();
            return new RedirectResult(RedirectResult.Status.LIVE, destination);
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

    private <T> T inTransaction(Supplier<T> operation) {
        return write(() -> Objects.requireNonNull(transaction.execute(status -> operation.get())));
    }

    private static <T> T write(Supplier<T> operation) {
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
