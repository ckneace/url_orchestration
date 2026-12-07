package com.example.shortener.repository;

import static java.util.concurrent.TimeUnit.SECONDS;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import com.example.shortener.model.ShortLink;
import java.sql.Connection;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.sql.Statement;
import java.util.ArrayList;
import java.util.List;
import java.util.Optional;
import java.util.UUID;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import javax.sql.DataSource;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.dao.DataIntegrityViolationException;
import org.springframework.jdbc.core.JdbcTemplate;

@SpringBootTest(webEnvironment = SpringBootTest.WebEnvironment.NONE, properties = {
        "spring.datasource.url=${SPRING_DATASOURCE_URL}",
        "spring.datasource.username=${SPRING_DATASOURCE_USERNAME}",
        "spring.datasource.password=${SPRING_DATASOURCE_PASSWORD}",
        "SHORTENER_LOCK_TIMEOUT_MS=731"
})
class JdbcShortLinkRepositoryTest {
    @Autowired
    private ShortLinkRepository repository;

    @Autowired
    private JdbcTemplate jdbc;

    @Autowired
    private DataSource dataSource;

    @Test
    void preservesCaseAndExistingRowsAndEnforcesNonnegativeBigintDefault() {
        String id = UUID.randomUUID().toString();
        String upper = id.substring(0, 7) + "A";
        String lower = id.substring(0, 7) + "a";
        String original = "https://example.invalid/" + id + "/upper";
        String other = "https://example.invalid/" + id + "/lower";
        try {
            assertThat(repository.insert(upper, original)).isTrue();
            assertThat(repository.insert(lower, other)).isTrue();
            assertThat(repository.insert(upper, other)).isFalse();
            assertThat(repository.find(upper)).contains(new ShortLink(upper, original, 0));
            assertThat(repository.find(lower)).contains(new ShortLink(lower, other, 0));
            assertThat(jdbc.queryForObject("""
                    SELECT pg_typeof(redirect_count)::text FROM public.short_links WHERE code = ?
                    """, String.class, upper)).isEqualTo("bigint");

            assertThatThrownBy(() -> jdbc.update("""
                    UPDATE public.short_links SET redirect_count = -1 WHERE code = ?
                    """, upper)).isInstanceOfSatisfying(DataIntegrityViolationException.class, failure -> {
                        assertThat(failure.getMostSpecificCause()).isInstanceOfSatisfying(SQLException.class,
                                sql -> assertThat(sql.getSQLState()).isEqualTo("23514"));
                    });
            assertThat(repository.find(upper)).contains(new ShortLink(upper, original, 0));
        } finally {
            jdbc.update("DELETE FROM public.short_links WHERE code = ? AND destination = ?", upper, original);
            jdbc.update("DELETE FROM public.short_links WHERE code = ? AND destination = ?", lower, other);
        }
    }

    @Test
    void concurrentIncrementsReturnTheDestinationAndKeepEveryUpdate() throws Exception {
        int requests = 8;
        int workers = 4;
        String id = UUID.randomUUID().toString();
        String code = id.substring(0, 8);
        String destination = "https://example.invalid/" + id + "?q=1#part";
        ExecutorService pool = Executors.newFixedThreadPool(workers);
        try {
            assertThat(repository.insert(code, destination)).isTrue();
            List<Future<Optional<String>>> increments = new ArrayList<>();
            for (int index = 0; index < requests; index++) {
                increments.add(pool.submit(() -> repository.incrementAndGetDestination(code)));
            }
            for (Future<Optional<String>> increment : increments) {
                assertThat(increment.get(5, SECONDS)).contains(destination);
            }
            assertThat(repository.find(code)).contains(new ShortLink(code, destination, requests));
            System.out.printf("JDBC concurrency: %d increments on one row with %d workers%n", requests, workers);
        } finally {
            pool.shutdownNow();
            jdbc.update("DELETE FROM public.short_links WHERE code = ? AND destination = ?", code, destination);
        }
    }

    @Test
    void appliesLockTimeoutToTwoSimultaneouslyBorrowedConnections() throws SQLException {
        try (Connection first = dataSource.getConnection(); Connection second = dataSource.getConnection()) {
            int firstBackend = assertLockTimeoutAndGetBackend(first);
            int secondBackend = assertLockTimeoutAndGetBackend(second);
            assertThat(firstBackend).isNotEqualTo(secondBackend);
            System.out.println("JDBC lock timeout: 731 ms on two simultaneously borrowed PostgreSQL backends");
        }
    }

    private static int assertLockTimeoutAndGetBackend(Connection connection) throws SQLException {
        try (Statement statement = connection.createStatement(); ResultSet result = statement.executeQuery(
                "SELECT pg_backend_pid(), current_setting('lock_timeout')")) {
            assertThat(result.next()).isTrue();
            assertThat(result.getString(2)).isEqualTo("731ms");
            return result.getInt(1);
        }
    }
}
