package com.example.shortener.model;

import com.fasterxml.jackson.annotation.JsonInclude;

public record UpdateExpirationResponse(String code, @JsonInclude(JsonInclude.Include.ALWAYS) String expiresAt) {}
