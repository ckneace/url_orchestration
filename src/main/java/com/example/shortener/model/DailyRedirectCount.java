package com.example.shortener.model;

import java.time.LocalDate;

public record DailyRedirectCount(LocalDate date, long redirectCount) {}
