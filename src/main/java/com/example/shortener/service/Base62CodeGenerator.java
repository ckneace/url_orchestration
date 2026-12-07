package com.example.shortener.service;

import java.security.SecureRandom;
import java.util.function.Supplier;
import org.springframework.stereotype.Component;

@Component
public class Base62CodeGenerator implements Supplier<String> {
    private static final String ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz";
    private final SecureRandom random = new SecureRandom();

    @Override
    public String get() {
        char[] code = new char[8];
        for (int index = 0; index < code.length; index++) {
            code[index] = ALPHABET.charAt(random.nextInt(ALPHABET.length()));
        }
        return new String(code);
    }
}
