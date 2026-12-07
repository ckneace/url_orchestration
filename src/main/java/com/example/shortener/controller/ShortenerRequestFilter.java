package com.example.shortener.controller;

import jakarta.servlet.FilterChain;
import jakarta.servlet.ServletException;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import java.io.IOException;
import java.util.concurrent.TimeUnit;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Component;
import org.springframework.web.filter.OncePerRequestFilter;
import org.springframework.web.servlet.HandlerMapping;

@Component
public class ShortenerRequestFilter extends OncePerRequestFilter {
    static final String FAILURE_CATEGORY = ShortenerRequestFilter.class.getName() + ".failure";
    private static final Logger LOG = LoggerFactory.getLogger(ShortenerRequestFilter.class);

    @Override
    protected void doFilterInternal(HttpServletRequest request, HttpServletResponse response,
                                    FilterChain chain) throws ServletException, IOException {
        long started = System.nanoTime();
        try {
            chain.doFilter(request, response);
        } finally {
            Object pattern = request.getAttribute(HandlerMapping.BEST_MATCHING_PATTERN_ATTRIBUTE);
            Object category = request.getAttribute(FAILURE_CATEGORY);
            LOG.info("route={} status={} elapsed_ms={} failure={}", pattern == null ? "unmatched" : pattern,
                    response.getStatus(), TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - started),
                    category == null ? "-" : category);
        }
    }
}
