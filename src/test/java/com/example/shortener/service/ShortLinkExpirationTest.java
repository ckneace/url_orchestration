package com.example.shortener.service;

import static com.example.shortener.model.RedirectResult.Status.EXPIRED;
import static com.example.shortener.model.RedirectResult.Status.LIVE;
import static com.example.shortener.model.RedirectResult.Status.MISSING;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verifyNoInteractions;

import com.example.shortener.model.RedirectResult;
import com.example.shortener.repository.ExpirationRepository;
import com.example.shortener.repository.ShortLinkRepository;
import java.time.Clock;
import java.time.Instant;
import java.util.ArrayList;
import java.util.List;
import java.util.function.Predicate;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

class ShortLinkExpirationTest {
    private static final String CODE = "AbC012xY";
    private static final String DESTINATION = "https://example.invalid/original?q=1#part";
    private static final Instant EXPIRY = Instant.parse("2030-05-01T12:00:00.123456Z");

    private final ShortLinkRepository legacy = mock(ShortLinkRepository.class);
    private final FakeExpirationRepository repository = new FakeExpirationRepository();
    private final Clock clock = mock(Clock.class);
    private final ShortLinkService service = new ShortLinkService(legacy, () -> CODE, repository, clock);

    @Test
    void missingParentDoesNotReadExpirationSampleTimeOrIncrement() {
        assertThat(service.evaluateRedirect("abC012xY")).isEqualTo(new RedirectResult(MISSING, null));
        assertThat(repository.events).containsExactly("lookup");
        assertThat(repository.count).isZero();
        verifyNoInteractions(clock, legacy);
    }

    @Test
    void missingExpirationKeepsTheLinkLive() {
        sampleAt(EXPIRY);

        assertThat(service.evaluateRedirect(CODE)).isEqualTo(new RedirectResult(LIVE, DESTINATION));
        assertThat(repository.count).isEqualTo(1);
        assertThat(repository.events).containsExactly("lookup", "lock", "read", "sample", "increment", "unlock");
        verifyNoInteractions(legacy);
    }

    @Test
    void oneMicrosecondBeforeExpirationIsLive() {
        repository.expiry = EXPIRY;
        sampleAt(EXPIRY.minusNanos(1_000));

        assertThat(service.evaluateRedirect(CODE)).isEqualTo(new RedirectResult(LIVE, DESTINATION));
        assertThat(repository.count).isEqualTo(1);
        assertThat(repository.events).containsExactly("lookup", "lock", "read", "sample", "increment", "unlock");
        verifyNoInteractions(legacy);
    }

    @ParameterizedTest
    @ValueSource(longs = {0, 1_000})
    void atOrAfterExpirationDoesNotIncrement(long nanosAfterExpiry) {
        repository.expiry = EXPIRY;
        sampleAt(EXPIRY.plusNanos(nanosAfterExpiry));

        assertThat(service.evaluateRedirect(CODE)).isEqualTo(new RedirectResult(EXPIRED, null));
        assertThat(repository.count).isZero();
        assertThat(repository.events).containsExactly("lookup", "lock", "read", "sample", "unlock");
        verifyNoInteractions(legacy);
    }

    @Test
    void failedClockReadPropagatesWithoutAnIncrement() {
        repository.expiry = EXPIRY;
        repository.count = 7;
        IllegalStateException failure = new IllegalStateException("test clock unavailable");
        org.mockito.Mockito.when(clock.instant()).thenAnswer(call -> {
            recordSample();
            throw failure;
        });

        assertThatThrownBy(() -> service.evaluateRedirect(CODE)).isSameAs(failure);
        assertThat(repository.count).isEqualTo(7);
        assertThat(repository.events).containsExactly("lookup", "lock", "read", "sample", "unlock");
        verifyNoInteractions(legacy);
    }

    private void sampleAt(Instant instant) {
        org.mockito.Mockito.when(clock.instant()).thenAnswer(call -> {
            recordSample();
            return instant;
        });
    }

    private void recordSample() {
        assertThat(repository.locked).isTrue();
        assertThat(repository.events).containsExactly("lookup", "lock", "read");
        repository.events.add("sample");
    }

    private static final class FakeExpirationRepository implements ExpirationRepository {
        private final List<String> events = new ArrayList<>();
        private Instant expiry;
        private int count;
        private boolean locked;

        @Override
        public boolean updateExpiration(String code, Instant expiresAt) {
            throw new AssertionError("Redirect must not update expiration");
        }

        @Override
        public RedirectResult evaluateRedirect(String code, Predicate<Instant> isExpired) {
            events.add("lookup");
            if (!CODE.equals(code)) {
                return new RedirectResult(MISSING, null);
            }
            locked = true;
            events.add("lock");
            try {
                Instant storedExpiry = expiry;
                events.add("read");
                if (isExpired.test(storedExpiry)) {
                    return new RedirectResult(EXPIRED, null);
                }
                count++;
                events.add("increment");
                return new RedirectResult(LIVE, DESTINATION);
            } finally {
                locked = false;
                events.add("unlock");
            }
        }
    }
}
