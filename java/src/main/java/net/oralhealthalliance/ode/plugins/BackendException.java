package net.oralhealthalliance.ode.plugins;

/** A backend failure. Messages never contain the bearer token. status 0 = transport failure. */
public class BackendException extends RuntimeException {
    private final int status;
    public BackendException(int status, String message) { super(message); this.status = status; }
    public int status() { return status; }
}
