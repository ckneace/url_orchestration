package com.example.shortener;

import static org.assertj.core.api.Assertions.assertThat;
import static org.springframework.boot.http.client.ClientHttpRequestFactorySettings.Redirects.DONT_FOLLOW;

import com.example.shortener.model.ApiError;
import com.example.shortener.model.CreateShortLinkRequest;
import com.example.shortener.model.CreateShortLinkResponse;
import com.example.shortener.model.ShortLink;
import com.example.shortener.model.ShortLinkAnalyticsResponse;
import java.net.URI;
import java.sql.Connection;
import java.sql.Statement;
import java.time.Duration;
import java.util.List;
import java.util.UUID;
import java.util.function.Supplier;
import javax.sql.DataSource;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.web.client.TestRestTemplate;
import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.jdbc.core.JdbcTemplate;

@SpringBootTest(webEnvironment = SpringBootTest.WebEnvironment.RANDOM_PORT, properties = {
        "spring.datasource.url=${SPRING_DATASOURCE_URL}",
        "spring.datasource.username=${SPRING_DATASOURCE_USERNAME}",
        "spring.datasource.password=${SPRING_DATASOURCE_PASSWORD}",
        "SHORTENER_LOCK_TIMEOUT_MS=250",
        "SHORTENER_CREATE_BURST=1000",
        "SHORTENER_CREATE_REFILL_PER_MINUTE=1000",
        "SHORTENER_READ_BURST=1000",
        "SHORTENER_READ_REFILL_PER_MINUTE=1000",
        "SHORTENER_PUBLIC_BASE_URL=http://127.0.0.1:8080"
})
class WriterRecoveryTest {
    private static final Duration LOCK_TIMEOUT = Duration.ofMillis(250);
    private static final Duration SCHEDULING_MARGIN = Duration.ofSeconds(2);
    private static final String CREATE_PATH = "/api/urls";

    @Autowired
    private TestRestTemplate http;

    @Autowired
    private DataSource dataSource;

    @Autowired
    private JdbcTemplate jdbc;

    @Test
    @Timeout(25)
    void blockedWritersReturnStorageBusyAndRecoverAfterRollback() throws Exception {
        String testOrigin = "https://example.invalid/" + UUID.randomUUID();
        String original = testOrigin + "/original?q=1#part";
        String next = testOrigin + "/next";
        try {
            CreateShortLinkResponse originalLink = create(original);
            String redirectPath = "/" + originalLink.code();
            List<ShortLink> before = storedRows(original, next);
            assertThat(before).containsExactly(new ShortLink(originalLink.code(), original, 0));

            try (Connection blocker = dataSource.getConnection()) {
                blocker.setAutoCommit(false);
                try (Statement statement = blocker.createStatement()) {
                    statement.execute("LOCK TABLE public.short_links IN SHARE MODE");
                    assertStorageBusy("create", () -> http.postForEntity(CREATE_PATH,
                            new CreateShortLinkRequest(next), ApiError.class));
                    assertThat(storedRows(original, next)).isEqualTo(before);
                    assertStorageBusy("redirect", () -> http.withRedirects(DONT_FOLLOW)
                            .getForEntity(redirectPath, ApiError.class));
                    assertThat(storedRows(original, next)).isEqualTo(before);
                } finally {
                    blocker.rollback();
                }
            }

            CreateShortLinkResponse recovered = create(next);
            ResponseEntity<Void> redirect = http.withRedirects(DONT_FOLLOW)
                    .getForEntity(redirectPath, Void.class);
            assertThat(redirect.getStatusCode()).isEqualTo(HttpStatus.FOUND);
            assertThat(redirect.getHeaders().getLocation()).isEqualTo(URI.create(original));
            assertThat(redirect.getHeaders().getCacheControl()).isEqualTo("no-store");
            assertThat(storedRows(original, next)).containsExactlyInAnyOrder(
                    new ShortLink(originalLink.code(), original, 1), new ShortLink(recovered.code(), next, 0));

            ResponseEntity<ShortLinkAnalyticsResponse> analytics = http.getForEntity(
                    CREATE_PATH + "/{code}/analytics", ShortLinkAnalyticsResponse.class, originalLink.code());
            assertThat(analytics.getStatusCode()).isEqualTo(HttpStatus.OK);
            assertThat(analytics.getBody()).isEqualTo(new ShortLinkAnalyticsResponse(originalLink.code(), 1));
            assertThat(storedRows(original, next)).containsExactlyInAnyOrder(
                    new ShortLink(originalLink.code(), original, 1), new ShortLink(recovered.code(), next, 0));
            System.out.println("HTTP recovery: one create and one redirect while locked, one retry of each after rollback, one analytics read");
        } finally {
            jdbc.update("DELETE FROM public.short_links WHERE destination IN (?, ?)", original, next);
        }
    }

    private void assertStorageBusy(String operation, Supplier<ResponseEntity<ApiError>> send) {
        long started = System.nanoTime();
        ResponseEntity<ApiError> response = send.get();
        Duration elapsed = Duration.ofNanos(System.nanoTime() - started);
        System.out.printf("HTTP %s under SHARE lock: %d ms elapsed, %d ms lock timeout, %d ms scheduling margin%n",
                operation, elapsed.toMillis(), LOCK_TIMEOUT.toMillis(), SCHEDULING_MARGIN.toMillis());
        assertThat(elapsed.compareTo(LOCK_TIMEOUT.plus(SCHEDULING_MARGIN))).isLessThanOrEqualTo(0);
        assertThat(response.getStatusCode()).isEqualTo(HttpStatus.SERVICE_UNAVAILABLE);
        assertThat(response.getHeaders().getContentType()).isNotNull()
                .matches(MediaType.APPLICATION_JSON::isCompatibleWith);
        assertThat(response.getHeaders().getLocation()).isNull();
        assertThat(response.getBody()).isEqualTo(new ApiError("storage_busy"));
    }

    private CreateShortLinkResponse create(String destination) {
        ResponseEntity<CreateShortLinkResponse> response = http.postForEntity(CREATE_PATH,
                new CreateShortLinkRequest(destination), CreateShortLinkResponse.class);
        assertThat(response.getStatusCode()).isEqualTo(HttpStatus.CREATED);
        CreateShortLinkResponse body = response.getBody();
        assertThat(body).isNotNull();
        assertThat(body.code()).matches("[0-9A-Za-z]{8}");
        assertThat(body.url()).isEqualTo(destination);
        assertThat(body.shortUrl()).isEqualTo("http://127.0.0.1:8080/" + body.code());
        return body;
    }

    private List<ShortLink> storedRows(String original, String next) {
        return jdbc.query("""
                SELECT code, destination, redirect_count FROM public.short_links
                WHERE destination IN (?, ?) ORDER BY code
                """, (row, index) -> new ShortLink(row.getString("code"), row.getString("destination"),
                row.getLong("redirect_count")), original, next);
    }
}
