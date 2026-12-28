# tools/

Test/reference utilities that are not part of the adapter package.

## build_release.py
Makes the files of a release that are the same for every computer: the Python package and the settings example. The container
images are made by the build. How a release is made: [CHANGE_MANAGEMENT.md](../../CHANGE_MANAGEMENT.md#releases).

## try_guide.py
Runs the commands of [the usage guide](../../docs/ONBOARDING.md) as written, in a new folder, and checks what the
guide promises. Port 8000 must be free. The build runs it on Windows, macOS and Linux, and with Docker:

```bash
python python/tools/build_release.py --out dist
python -X utf8 python/tools/try_guide.py --files dist --shell bash
```

Without `--files`, it downloads the published release, as a new user does. With `--docker` in place of `--shell`, it uses the
container image, which must be in `dist` too.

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
