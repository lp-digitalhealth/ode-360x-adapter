package net.oralhealthalliance.ode.ports;

/** One object to publish. */
public record PublishObject(byte[] bytes, String contentType, String name) {}
