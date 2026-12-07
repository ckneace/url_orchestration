package com.example.shortener.service;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.content;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

import com.example.shortener.controller.ApiErrorHandler;
import com.example.shortener.controller.ShortLinkController;
import com.example.shortener.model.ShortLink;
import com.example.shortener.repository.ShortLinkRepository;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.nio.charset.StandardCharsets;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import org.junit.jupiter.api.Test;
import org.springframework.http.MediaType;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;

class ShortLinkServiceTest {
    private static final String UPPER_CODE = "AbC012xY";
    private static final String LOWER_CODE = "abC012xY";
    private static final String ORIGINAL = "https://example.invalid/original";
    private static final String DESTINATION = "https://example.invalid/new?q=1#part";

    private final FakeRepository repository = new FakeRepository();

    @Test
    void generatesEightAsciiBase62Characters() {
        Base62CodeGenerator generator = new Base62CodeGenerator();
        for (int sample = 0; sample < 128; sample++) {
            assertThat(generator.get()).matches("[0-9A-Za-z]{8}");
        }
    }

    @Test
    void succeedsOnFifthAttemptAndPreservesCaseAndExistingLink() {
        ShortLink existing = new ShortLink(UPPER_CODE, ORIGINAL, 7);
        repository.links.put(UPPER_CODE, existing);
        ShortLinkService service = serviceWithCodes(UPPER_CODE, UPPER_CODE, UPPER_CODE, UPPER_CODE, LOWER_CODE);

        ShortLink created = service.create(DESTINATION);

        assertThat(created).isEqualTo(new ShortLink(LOWER_CODE, DESTINATION, 0));
        assertThat(repository.attempts).containsExactly(UPPER_CODE, UPPER_CODE, UPPER_CODE, UPPER_CODE, LOWER_CODE);
        assertThat(repository.links).containsExactlyInAnyOrderEntriesOf(Map.of(UPPER_CODE, existing, LOWER_CODE, created));
        assertThat(service.redirect(LOWER_CODE)).contains(DESTINATION);
        assertThat(service.analytics(LOWER_CODE)).contains(new ShortLink(LOWER_CODE, DESTINATION, 1));
        assertThat(service.analytics(UPPER_CODE)).contains(existing);
    }

    @Test
    void fiveConflictsMapToServiceUnavailableAndLeaveExistingLinkIntact() throws Exception {
        ShortLink existing = new ShortLink(UPPER_CODE, ORIGINAL, 7);
        repository.links.put(UPPER_CODE, existing);
        ShortLinkService service = serviceWithCodes(UPPER_CODE, UPPER_CODE, UPPER_CODE, UPPER_CODE, UPPER_CODE);
        ShortLinkController controller = new ShortLinkController(service,
                new RateLimiter(10, 10, 120, 120, 10, 600, () -> 0L),
                new ObjectMapper(), "http://127.0.0.1:8080");

        MockMvcBuilders.standaloneSetup(controller).setControllerAdvice(new ApiErrorHandler()).build()
                .perform(post("/api/urls").contentType(MediaType.APPLICATION_JSON)
                        .content("{\"url\":\"" + DESTINATION + "\"}"))
                .andExpect(status().isServiceUnavailable())
                .andExpect(content().contentTypeCompatibleWith(MediaType.APPLICATION_JSON))
                .andExpect(content().json("{\"error\":\"code_collision_exhausted\"}"));

        assertThat(repository.attempts).containsExactly(UPPER_CODE, UPPER_CODE, UPPER_CODE, UPPER_CODE, UPPER_CODE);
        assertThat(repository.links).containsExactlyEntriesOf(Map.of(UPPER_CODE, existing));
    }

    @Test
    void rejectsInvalidDestinationsBeforeInsertAndMeasuresUtf8Bytes() {
        String prefix = "https://example.invalid/";
        String boundary = prefix + "é".repeat((2048 - prefix.length()) / 2);
        assertThat(boundary.getBytes(StandardCharsets.UTF_8)).hasSize(2048);
        ShortLinkService service = serviceWithCodes(UPPER_CODE);

        for (String invalid : new String[] {null, "/relative", "http:///no-host",
                "ftp://example.invalid/file", "https://user:pass@example.invalid/", boundary + "a"}) {
            assertThatThrownBy(() -> service.create(invalid))
                    .isInstanceOf(ShortLinkService.InvalidDestinationException.class);
        }
        assertThat(repository.attempts).isEmpty();
        assertThat(service.create(boundary)).isEqualTo(new ShortLink(UPPER_CODE, boundary, 0));
    }

    private ShortLinkService serviceWithCodes(String... codes) {
        ArrayDeque<String> remaining = new ArrayDeque<>(List.of(codes));
        return new ShortLinkService(repository, remaining::removeFirst);
    }

    private static final class FakeRepository implements ShortLinkRepository {
        private final Map<String, ShortLink> links = new HashMap<>();
        private final List<String> attempts = new ArrayList<>();

        @Override
        public boolean insert(String code, String destination) {
            attempts.add(code);
            return links.putIfAbsent(code, new ShortLink(code, destination, 0)) == null;
        }

        @Override
        public Optional<String> incrementAndGetDestination(String code) {
            ShortLink link = links.computeIfPresent(code, (key, current) ->
                    new ShortLink(key, current.destination(), current.redirectCount() + 1));
            return Optional.ofNullable(link).map(ShortLink::destination);
        }

        @Override
        public Optional<ShortLink> find(String code) {
            return Optional.ofNullable(links.get(code));
        }
    }
}
