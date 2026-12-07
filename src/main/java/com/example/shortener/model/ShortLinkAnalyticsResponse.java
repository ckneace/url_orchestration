package com.example.shortener.model;

import java.util.List;

public record ShortLinkAnalyticsResponse(String code, long redirectCount, List<DailyRedirectCount> days) {}
