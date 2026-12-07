package com.example.shortener.repository;

import static com.example.shortener.model.RedirectResult.Status.EXPIRED;
import static com.example.shortener.model.RedirectResult.Status.LIVE;
import static org.assertj.core.api.Assertions.assertThat;

import com.example.shortener.model.RedirectResult;
import com.example.shortener.model.ShortLink;
import java.sql.Connection;
import java.sql.SQLException;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.util.List;
import java.util.UUID;
import javax.sql.DataSource;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.SingleConnectionDataSource;

@SpringBootTest(webEnvironment = SpringBootTest.WebEnvironment.NONE, properties = {
        "spring.datasource.url=${SPRING_DATASOURCE_URL}",
        "spring.datasource.username=${SPRING_DATASOURCE_USERNAME}",
        "spring.datasource.password=${SPRING_DATASOURCE_PASSWORD}"
})
class JdbcExpirationRepositoryTest {
    @Autowired
    private JdbcShortLinkRepository repository;

    @Autowired
    private JdbcTemplate jdbc;

    @Autowired
    private DataSource dataSource;

    @Test
    void declaresOnlyTheApprovedColumnsConstraintsAndPrimaryKeyIndex() {
        assertThat(jdbc.queryForList("""
                SELECT attname || '|' || format_type(atttypid, atttypmod) || '|'
                       || COALESCE(collname, '') || '|' || attnotnull::text || '|' || atthasdef::text
                FROM pg_attribute LEFT JOIN pg_collation ON pg_collation.oid = attcollation
                WHERE attrelid = 'public.short_link_expirations'::regclass
                  AND attnum > 0 AND NOT attisdropped
                ORDER BY attnum
                """, String.class)).containsExactly(
                "code|character varying(8)|C|true|false",
                "expires_at|timestamp(6) with time zone||true|false");

        assertThat(jdbc.queryForList("""
                SELECT pg_get_constraintdef(oid)
                FROM pg_constraint
                WHERE conrelid = 'public.short_link_expirations'::regclass
                  AND contype <> 'n'
                ORDER BY contype
                """, String.class)).satisfiesExactly(
                fk -> assertThat(fk).matches("FOREIGN KEY \\(code\\) REFERENCES (public\\.)?short_links\\(code\\) ON DELETE CASCADE"),
                pk -> assertThat(pk).isEqualTo("PRIMARY KEY (code)"));
        assertThat(jdbc.queryForObject("""
                SELECT confrelid = 'public.short_links'::regclass
                FROM pg_constraint
                WHERE conrelid = 'public.short_link_expirations'::regclass AND contype = 'f'
                """, Boolean.class)).isTrue();
        assertThat(jdbc.queryForList("""
                SELECT indisprimary FROM pg_index
                WHERE indrelid = 'public.short_link_expirations'::regclass
                """, Boolean.class)).containsExactly(true);
    }

    @Test
    void commitsSetReplaceAndRepeatedClearAndCascadesOnlyOnParentDelete() throws SQLException {
        String id = UUID.randomUUID().toString();
        String prefix = id.substring(0, 7);
        String code = prefix + "A";
        String control = prefix + "a";
        String missing = prefix + "B";
        String destination = "https://example.invalid/" + id;
        String controlDestination = destination + "/control";
        Instant first = Instant.parse("2030-05-01T12:00:00.123456Z");
        Instant replacement = Instant.parse("2030-05-02T13:00:00.654321Z");
        try {
            assertThat(repository.insert(code, destination)).isTrue();
            assertThat(repository.insert(control, controlDestination)).isTrue();
            assertThat(expirations(code)).isEmpty();
            assertThat(expirations(control)).isEmpty();
            assertThat(repository.evaluateRedirect(code, expiresAt -> {
                assertThat(expiresAt).isNull();
                return false;
            })).isEqualTo(new RedirectResult(LIVE, destination));
            ShortLink original = new ShortLink(code, destination, 1);
            ShortLink peer = new ShortLink(control, controlDestination, 0);

            assertThat(repository.find(missing)).isEmpty();
            assertThat(repository.updateExpiration(missing, first)).isFalse();
            assertThat(repository.updateExpiration(missing, null)).isFalse();
            assertThat(expirations(missing)).isEmpty();

            try (Connection connection = dataSource.getConnection()) {
                JdbcTemplate session = new JdbcTemplate(new SingleConnectionDataSource(connection, true));
                JdbcShortLinkRepository sessionRepository = new JdbcShortLinkRepository(session);
                try {
                    session.execute("SET TIME ZONE 'Pacific/Auckland'");
                    assertThat(sessionRepository.updateExpiration(code, first)).isTrue();
                    assertThat(expirations(code)).containsExactly(first);
                    assertThat(repository.find(code)).contains(original);

                    session.execute("SET TIME ZONE 'America/Los_Angeles'");
                    assertThat(sessionRepository.evaluateRedirect(code, expiresAt -> {
                        assertThat(expiresAt).isEqualTo(first);
                        return true;
                    })).isEqualTo(new RedirectResult(EXPIRED, null));
                    assertThat(sessionRepository.updateExpiration(code, replacement)).isTrue();
                    assertThat(expirations(code)).containsExactly(replacement);
                } finally {
                    session.execute("RESET TIME ZONE");
                }
            }

            assertThat(repository.updateExpiration(control, first)).isTrue();
            assertThat(expirations(code)).containsExactly(replacement);
            assertThat(expirations(control)).containsExactly(first);
            assertThat(repository.find(code)).contains(original);
            for (int attempt = 0; attempt < 2; attempt++) {
                assertThat(repository.updateExpiration(code, null)).isTrue();
                assertThat(expirations(code)).isEmpty();
                assertThat(repository.find(code)).contains(original);
                assertThat(repository.find(control)).contains(peer);
                assertThat(expirations(control)).containsExactly(first);
            }

            assertThat(repository.updateExpiration(code, replacement)).isTrue();
            assertThat(deleteParent(code, destination)).isEqualTo(1);
            assertThat(expirations(code)).isEmpty();
            assertThat(repository.find(control)).contains(peer);
            assertThat(expirations(control)).containsExactly(first);
        } finally {
            deleteParent(code, destination);
            deleteParent(control, controlDestination);
        }
    }

    private List<Instant> expirations(String code) {
        return jdbc.query("SELECT expires_at FROM public.short_link_expirations WHERE code = ?",
                (row, index) -> row.getObject(1, OffsetDateTime.class).toInstant(), code);
    }

    private int deleteParent(String code, String destination) {
        return jdbc.update("DELETE FROM public.short_links WHERE code = ? AND destination = ?", code, destination);
    }
}
