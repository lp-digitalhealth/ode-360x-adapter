"""`ode_adapter.app` opens its store and its audit log when it is imported. In the tests it writes no file."""
import os

os.environ["ODE_ADAPTER_STORE_FILE"] = os.environ["ODE_ADAPTER_AUDIT_FILE"] = ""
