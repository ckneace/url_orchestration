package com.example.shortener.model;

public record ShortLink(String code, String destination, long redirectCount) {}
