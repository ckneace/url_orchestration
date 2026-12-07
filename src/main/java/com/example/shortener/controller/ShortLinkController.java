package com.example.shortener.controller;

import com.example.shortener.controller.ApiErrorHandler.Failure;
import com.example.shortener.model.CreateShortLinkRequest;
import com.example.shortener.model.CreateShortLinkResponse;
import com.example.shortener.model.RedirectResult;
import com.example.shortener.model.ShortLink;
import com.example.shortener.model.ShortLinkAnalyticsResponse;
import com.example.shortener.model.UpdateExpirationRequest;
import com.example.shortener.model.UpdateExpirationResponse;
import com.example.shortener.service.RateLimiter;
import com.example.shortener.service.ShortLinkService;
import com.fasterxml.jackson.core.JsonParser;
import com.fasterxml.jackson.databind.DeserializationFeature;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.ObjectReader;
import jakarta.servlet.http.HttpServletRequest;
import java.io.IOException;
import java.net.URI;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.time.OffsetDateTime;
import java.time.format.DateTimeParseException;
import java.util.Enumeration;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.CacheControl;
import org.springframework.http.HttpHeaders;
import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PatchMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestMethod;
import org.springframework.web.bind.annotation.RestController;

@RestController
public class ShortLinkController {
    private static final int MAX_BODY_BYTES = 8_192;
    private static final Pattern BEARER = Pattern.compile("(?i:Bearer) +([A-Za-z0-9._~+/\\-]+=*)");
    private static final Pattern EXPIRATION = Pattern.compile(
            "(?!0000)[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-5][0-9](?:\\.[0-9]{1,6})?Z");

    private final ShortLinkService service;
    private final RateLimiter limiter;
    private final ObjectReader json;
    private final String publicOrigin;
    private final byte[] operatorDigest;
    private final boolean legacyRedirect;

    public ShortLinkController(ShortLinkService service, RateLimiter limiter, ObjectMapper mapper,
                               String publicBaseUrl) {
        this(service, limiter, mapper, publicBaseUrl, "", true);
    }

    @Autowired
    public ShortLinkController(ShortLinkService service, RateLimiter limiter, ObjectMapper mapper,
                               @Value("${shortener.public-base-url}") String publicBaseUrl,
                               @Value("${SHORTENER_OPERATOR_TOKEN:}") String operatorToken) {
        this(service, limiter, mapper, publicBaseUrl, operatorToken, false);
    }

    private ShortLinkController(ShortLinkService service, RateLimiter limiter, ObjectMapper mapper,
                                String publicBaseUrl, String operatorToken, boolean legacyRedirect) {
        this.service = service;
        this.limiter = limiter;
        this.operatorDigest = operatorToken.isEmpty() ? null : digest(operatorToken);
        this.legacyRedirect = legacyRedirect;
        this.json = mapper.readerFor(JsonNode.class)
                .with(JsonParser.Feature.STRICT_DUPLICATE_DETECTION)
                .with(DeserializationFeature.FAIL_ON_TRAILING_TOKENS);
        URI origin = ShortLinkService.httpUri(publicBaseUrl);
        if (origin == null || origin.getRawQuery() != null || origin.getRawFragment() != null
                || !(origin.getRawPath().isEmpty() || origin.getRawPath().equals("/"))
                || origin.getPort() > 65_535) {
            throw new IllegalArgumentException("SHORTENER_PUBLIC_BASE_URL must be an HTTP(S) origin");
        }
        this.publicOrigin = origin.getScheme() + "://" + origin.getRawAuthority();
    }

    @PostMapping("/api/urls")
    public ResponseEntity<CreateShortLinkResponse> create(HttpServletRequest request) {
        charge(request, true);
        ShortLink link = service.create(readCreateRequest(request).url());
        return ResponseEntity.status(HttpStatus.CREATED).contentType(MediaType.APPLICATION_JSON)
                .body(new CreateShortLinkResponse(link.code(), link.destination(), publicOrigin + "/" + link.code()));
    }

    @PatchMapping("/api/urls/{code}")
    public ResponseEntity<UpdateExpirationResponse> updateExpiration(@PathVariable String code,
                                                                      HttpServletRequest request) {
        authorize(request);
        charge(request, true);
        UpdateExpirationRequest update = readExpirationRequest(request);
        if (!service.updateExpiration(code, update.expiresAt())) {
            throw new Failure(HttpStatus.NOT_FOUND, "not_found");
        }
        return ResponseEntity.ok().contentType(MediaType.APPLICATION_JSON)
                .body(new UpdateExpirationResponse(code, update.expiresAt() == null ? null : update.expiresAt().toString()));
    }

    @RequestMapping(path = "/{code}", method = {RequestMethod.GET, RequestMethod.HEAD})
    public ResponseEntity<Void> redirect(@PathVariable String code, HttpServletRequest request) {
        if (request.getMethod().equals("HEAD")) {
            return ResponseEntity.status(HttpStatus.METHOD_NOT_ALLOWED).header(HttpHeaders.ALLOW, "GET").build();
        }
        charge(request, false);
        String destination = legacyRedirect
                ? service.redirect(code).orElseThrow(() -> new Failure(HttpStatus.NOT_FOUND, "not_found"))
                : liveDestination(service.evaluateRedirect(code));
        return ResponseEntity.status(HttpStatus.FOUND).cacheControl(CacheControl.noStore())
                .header(HttpHeaders.LOCATION, URI.create(destination).toASCIIString()).build();
    }

    private static String liveDestination(RedirectResult result) {
        return switch (result.status()) {
            case LIVE -> result.destination();
            case MISSING -> throw new Failure(HttpStatus.NOT_FOUND, "not_found");
            case EXPIRED -> throw new Failure(HttpStatus.GONE, "expired");
        };
    }

    @GetMapping("/api/urls/{code}/analytics")
    public ResponseEntity<ShortLinkAnalyticsResponse> analytics(@PathVariable String code,
                                                                 HttpServletRequest request) {
        if (request.getMethod().equals("HEAD")) {
            return ResponseEntity.status(HttpStatus.METHOD_NOT_ALLOWED).header(HttpHeaders.ALLOW, "GET").build();
        }
        charge(request, false);
        ShortLink link = service.analytics(code)
                .orElseThrow(() -> new Failure(HttpStatus.NOT_FOUND, "not_found"));
        return ResponseEntity.ok().contentType(MediaType.APPLICATION_JSON)
                .body(new ShortLinkAnalyticsResponse(link.code(), link.redirectCount()));
    }

    private void authorize(HttpServletRequest request) {
        if (operatorDigest == null) {
            throw new Failure(HttpStatus.SERVICE_UNAVAILABLE, "management_unavailable");
        }
        Enumeration<String> headers = request.getHeaders(HttpHeaders.AUTHORIZATION);
        if (headers != null && headers.hasMoreElements()) {
            Matcher bearer = BEARER.matcher(headers.nextElement());
            if (!headers.hasMoreElements() && bearer.matches()
                    && MessageDigest.isEqual(operatorDigest, digest(bearer.group(1)))) {
                return;
            }
        }
        throw new Failure(HttpStatus.UNAUTHORIZED, "unauthorized");
    }

    private static byte[] digest(String credential) {
        try {
            return MessageDigest.getInstance("SHA-256").digest(credential.getBytes(StandardCharsets.UTF_8));
        } catch (NoSuchAlgorithmException exception) {
            throw new IllegalStateException("SHA-256 unavailable", exception);
        }
    }

    private void charge(HttpServletRequest request, boolean creation) {
        long retryAfter = limiter.tryAcquire(request.getRemoteAddr(), creation);
        if (retryAfter > 0) {
            throw new Failure(HttpStatus.TOO_MANY_REQUESTS, "rate_limited", retryAfter);
        }
    }

    private CreateShortLinkRequest readCreateRequest(HttpServletRequest request) {
        JsonNode value = readOnlyField(request, "url");
        if (!value.isTextual()) {
            throw invalidRequest();
        }
        return new CreateShortLinkRequest(value.textValue());
    }

    private UpdateExpirationRequest readExpirationRequest(HttpServletRequest request) {
        JsonNode value = readOnlyField(request, "expiresAt");
        if (value.isNull()) {
            return new UpdateExpirationRequest(null);
        }
        if (value.isTextual() && EXPIRATION.matcher(value.textValue()).matches()) {
            try {
                return new UpdateExpirationRequest(OffsetDateTime.parse(value.textValue()).toInstant());
            } catch (DateTimeParseException ignored) {
                // Do not expose details from submitted input.
            }
        }
        throw invalidRequest();
    }

    private JsonNode readOnlyField(HttpServletRequest request, String field) {
        MediaType contentType = null;
        try {
            if (request.getContentType() != null) {
                contentType = MediaType.parseMediaType(request.getContentType());
            }
        } catch (IllegalArgumentException ignored) {
            // Malformed media types receive the same response as unsupported types.
        }
        if (contentType == null || !MediaType.APPLICATION_JSON.equalsTypeAndSubtype(contentType)) {
            throw new Failure(HttpStatus.UNSUPPORTED_MEDIA_TYPE, "unsupported_media_type");
        }
        if (request.getContentLengthLong() > MAX_BODY_BYTES) {
            throw new Failure(HttpStatus.PAYLOAD_TOO_LARGE, "body_too_large");
        }
        try {
            byte[] bytes = request.getInputStream().readNBytes(MAX_BODY_BYTES + 1);
            if (bytes.length > MAX_BODY_BYTES) {
                throw new Failure(HttpStatus.PAYLOAD_TOO_LARGE, "body_too_large");
            }
            String body = StandardCharsets.UTF_8.newDecoder().decode(ByteBuffer.wrap(bytes)).toString();
            JsonNode object = json.readValue(body);
            if (object != null && object.isObject() && object.size() == 1 && object.has(field)) {
                return object.get(field);
            }
        } catch (IOException ignored) {
            // Parsing and decoding details may contain submitted input.
        }
        throw invalidRequest();
    }

    private static Failure invalidRequest() {
        return new Failure(HttpStatus.BAD_REQUEST, "invalid_request");
    }
}
