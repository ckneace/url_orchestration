package com.example.shortener.model;

public record CreateShortLinkResponse(String code, String url, String shortUrl) {}
