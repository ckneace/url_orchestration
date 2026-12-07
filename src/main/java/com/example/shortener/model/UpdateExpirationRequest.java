package com.example.shortener.model;

import java.time.Instant;

public record UpdateExpirationRequest(Instant expiresAt) {}
