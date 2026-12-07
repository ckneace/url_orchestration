package com.example.shortener.controller;

import com.example.shortener.controller.ApiErrorHandler.Failure;
import com.example.shortener.model.CreateShortLinkRequest;
import com.example.shortener.model.CreateShortLinkResponse;
import com.example.shortener.model.ShortLink;
import com.example.shortener.model.ShortLinkAnalyticsResponse;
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
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.CacheControl;
import org.springframework.http.HttpHeaders;
import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestMethod;
import org.springframework.web.bind.annotation.RestController;

@RestController
public class ShortLinkController {
    private static final int MAX_BODY_BYTES = 8_192;

    private final ShortLinkService service;
    private final RateLimiter limiter;
    private final ObjectReader json;
    private final String publicOrigin;

    public ShortLinkController(ShortLinkService service, RateLimiter limiter, ObjectMapper mapper,
                               @Value("${shortener.public-base-url}") String publicBaseUrl) {
        this.service = service;
        this.limiter = limiter;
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

    @RequestMapping(path = "/{code}", method = {RequestMethod.GET, RequestMethod.HEAD})
    public ResponseEntity<Void> redirect(@PathVariable String code, HttpServletRequest request) {
        if (request.getMethod().equals("HEAD")) {
            return ResponseEntity.status(HttpStatus.METHOD_NOT_ALLOWED).header(HttpHeaders.ALLOW, "GET").build();
        }
        charge(request, false);
        String destination = service.redirect(code)
                .orElseThrow(() -> new Failure(HttpStatus.NOT_FOUND, "not_found"));
        return ResponseEntity.status(HttpStatus.FOUND).cacheControl(CacheControl.noStore())
                .header(HttpHeaders.LOCATION, URI.create(destination).toASCIIString()).build();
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

    private void charge(HttpServletRequest request, boolean creation) {
        long retryAfter = limiter.tryAcquire(request.getRemoteAddr(), creation);
        if (retryAfter > 0) {
            throw new Failure(HttpStatus.TOO_MANY_REQUESTS, "rate_limited", retryAfter);
        }
    }

    private CreateShortLinkRequest readCreateRequest(HttpServletRequest request) {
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
            if (object != null && object.isObject() && object.size() == 1 && object.path("url").isTextual()) {
                return new CreateShortLinkRequest(object.get("url").textValue());
            }
        } catch (IOException ignored) {
            // Parsing and decoding details may contain submitted input.
        }
        throw new Failure(HttpStatus.BAD_REQUEST, "invalid_request");
    }
}
