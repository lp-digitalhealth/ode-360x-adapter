# tools/

Test/reference utilities that are not part of the adapter package.

## try_guide.py
Runs the Python commands of [the usage guide](../../docs/ONBOARDING.md) as written, in a new folder, and checks what the
guide promises. Port 8000 must be free. Your work must be committed, and on a branch `main`
with at least one commit before it (`git checkout -B main` in a copy): the guide takes a new version from there. The build runs it on Windows, macOS and Linux:

```bash
python -X utf8 python/tools/try_guide.py --shell bash
```

## stub_360x_server.py
Stands in for the medical-side Referral Initiator's 360X endpoint, over plain HTTP,
so the adapter's **outbound** path can be tested without Direct/HISP/XDM.

```
adapter  --(http transport)-->  POST /360x/receive  -->  stub_360x_server
```

Run it (from this `python/` directory):
```bash
pip install -e ".[server,fhir]"
uvicorn tools.stub_360x_server:app --port 9000
```
Then run the adapter with the `http` transport pointed at it:
```bash
export ODE_ADAPTER_IHE_TRANSPORT=http
export ODE_ADAPTER_IHE_OUTBOUND_URL=http://localhost:9000/360x/receive
```
Inspect what it received: `GET http://localhost:9000/360x/received`
