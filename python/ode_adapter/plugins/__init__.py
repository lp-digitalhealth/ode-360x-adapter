"""Built-in plugins. Importing this package registers them via decorators."""
from .fhir import file_out, generic_r4, onyx, medplum, ohia_test_server   # noqa: F401
from .ihe import json_envelope, xdm_zip, direct_smtp, http_transport, mailbox   # noqa: F401
from .. import arex_client, arex_server                           # noqa: E402,F401  (fetcher/publisher plugins)
