package com.example.shortener.repository;

import com.example.shortener.model.ShortLink;
import java.sql.SQLException;
import java.util.Optional;
import java.util.function.Supplier;
import org.springframework.dao.DataAccessException;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Repository;

@Repository
public class JdbcShortLinkRepository implements ShortLinkRepository {
    private final JdbcTemplate jdbc;

    public JdbcShortLinkRepository(JdbcTemplate jdbc) {
        this.jdbc = jdbc;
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
    public Optional<ShortLink> find(String code) {
        return jdbc.query("""
                SELECT code, destination, redirect_count FROM public.short_links WHERE code = ?
                """, (row, index) -> new ShortLink(row.getString("code"), row.getString("destination"),
                row.getLong("redirect_count")), code).stream().findFirst();
    }

    // Each write is one statement on an autocommit connection. PostgreSQL rolls back failed statements.
    private static <T> T write(Supplier<T> statement) {
        try {
            return statement.get();
        } catch (DataAccessException exception) {
            for (Throwable cause = exception.getCause(); cause != null; cause = cause.getCause()) {
                if (cause instanceof SQLException sql && "55P03".equals(sql.getSQLState())) {
                    throw new StorageBusyException(exception);
                }
            }
            throw exception;
        }
    }
}
