package com.example.shortener.service;

import java.io.IOException;
import java.io.InputStream;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Clock;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.time.ZoneId;
import java.time.ZoneOffset;
import java.time.format.DateTimeParseException;
import java.util.Objects;
import java.util.regex.Pattern;

public final class FileUtcClock extends Clock {
    private static final int MAX_BYTES = 64;
    private static final Pattern UTC_LINE = Pattern.compile(
            "([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-5][0-9](?:\\.[0-9]{1,9})?Z)(?:\\r?\\n)?");

    private final Path path;
    private final ZoneId zone;

    public FileUtcClock(Path path) {
        this(path, ZoneOffset.UTC);
    }

    private FileUtcClock(Path path, ZoneId zone) {
        this.path = path;
        this.zone = Objects.requireNonNull(zone);
    }

    @Override
    public ZoneId getZone() {
        return zone;
    }

    @Override
    public Clock withZone(ZoneId zone) {
        return new FileUtcClock(path, zone);
    }

    @Override
    public Instant instant() {
        if (Files.isRegularFile(path)) {
            // Open the current path on each sample so atomic replacement is visible.
            try (InputStream input = Files.newInputStream(path)) {
                byte[] bytes = input.readNBytes(MAX_BYTES + 1);
                if (bytes.length <= MAX_BYTES) {
                    String value = StandardCharsets.UTF_8.newDecoder().decode(ByteBuffer.wrap(bytes)).toString();
                    var match = UTC_LINE.matcher(value);
                    if (match.matches()) {
                        return OffsetDateTime.parse(match.group(1)).toInstant();
                    }
                }
            } catch (IOException | DateTimeParseException ignored) {
                // Keep file content and I/O details out of request diagnostics.
            }
        }
        throw new IllegalStateException("SHORTENER_TEST_CLOCK_FILE must be a readable regular file containing one UTC instant");
    }
}
