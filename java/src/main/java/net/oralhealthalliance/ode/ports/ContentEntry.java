package net.oralhealthalliance.ode.ports;

/** One content entry to pull: id, ARex content URL, declared type, size and SHA-256 (hex). */
public record ContentEntry(String id, String url, String contentType, Long size, String sha256) {}
