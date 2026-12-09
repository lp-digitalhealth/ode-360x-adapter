package net.oralhealthalliance.ode.plugins;

/** The server refused the content as bad input (422). Never retried. */
public class BadInputException extends BackendException {
    public BadInputException(String message) { super(422, message); }
}
