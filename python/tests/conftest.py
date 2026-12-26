"""`ode_adapter.app` opens its store when it is imported. In the tests it writes no file."""
import os

os.environ["ODE_ADAPTER_STORE_FILE"] = ""
