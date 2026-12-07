package com.example.shortener.model;

public record RedirectResult(Status status, String destination) {
    public enum Status { LIVE, EXPIRED, MISSING }
}
