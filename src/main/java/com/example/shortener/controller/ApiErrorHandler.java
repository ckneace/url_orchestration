package com.example.shortener.controller;

import com.example.shortener.model.ApiError;
import com.example.shortener.repository.ShortLinkRepository.StorageBusyException;
import com.example.shortener.service.ShortLinkService.CodeCollisionExhaustedException;
import com.example.shortener.service.ShortLinkService.InvalidDestinationException;
import jakarta.servlet.http.HttpServletRequest;
import org.springframework.dao.DataAccessException;
import org.springframework.http.CacheControl;
import org.springframework.http.HttpHeaders;
import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.transaction.TransactionException;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.RestControllerAdvice;

@RestControllerAdvice(assignableTypes = ShortLinkController.class)
public class ApiErrorHandler {
    @ExceptionHandler(Exception.class)
    public ResponseEntity<ApiError> handle(Exception exception, HttpServletRequest request) {
        Failure failure = switch (exception) {
            case Failure known -> known;
            case InvalidDestinationException ignored -> new Failure(HttpStatus.BAD_REQUEST, "invalid_request");
            case StorageBusyException ignored -> new Failure(HttpStatus.SERVICE_UNAVAILABLE, "storage_busy");
            case CodeCollisionExhaustedException ignored ->
                    new Failure(HttpStatus.SERVICE_UNAVAILABLE, "code_collision_exhausted");
            default -> new Failure(HttpStatus.INTERNAL_SERVER_ERROR, "internal_error");
        };
        request.setAttribute(ShortenerRequestFilter.FAILURE_CATEGORY,
                exception instanceof DataAccessException || exception instanceof TransactionException
                        ? "storage_error" : failure.error);
        ResponseEntity.BodyBuilder response = ResponseEntity.status(failure.status)
                .contentType(MediaType.APPLICATION_JSON);
        if (failure.retryAfter > 0) {
            response.header(HttpHeaders.RETRY_AFTER, Long.toString(failure.retryAfter));
        }
        if (failure.status == HttpStatus.UNAUTHORIZED) {
            response.header(HttpHeaders.WWW_AUTHENTICATE, "Bearer");
        }
        if (failure.status == HttpStatus.GONE) {
            response.cacheControl(CacheControl.noStore());
        }
        return response.body(new ApiError(failure.error));
    }

    static final class Failure extends RuntimeException {
        private final HttpStatus status;
        private final String error;
        private final long retryAfter;

        Failure(HttpStatus status, String error) {
            this(status, error, 0);
        }

        Failure(HttpStatus status, String error, long retryAfter) {
            this.status = status;
            this.error = error;
            this.retryAfter = retryAfter;
        }
    }
}
