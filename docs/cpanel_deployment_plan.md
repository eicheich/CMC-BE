# cPanel deployment plan (approval required)

## Host constraints and application mode

The reported host uses CloudLinux LVE (4 GiB physical memory, one CPU allocation, 8 MiB/s I/O, 1,000 IOPS, 40 entry processes, 100 processes) and offers Setup Python App with SSH and a managed virtual environment. Choose Python **3.12** if available (otherwise 3.11); the backend requires at least 3.10. Install the base `requirements.txt` first and keep `CMC_ML_SHADOW=0`. The optional `requirements-ml.txt` adds scikit-learn 1.6.1, pandas, joblib, NumPy, and SciPy; enable it only after measuring available memory and verifying compatible wheels/model inference on the host.

CloudLinux documents Setup Python App's startup file and entry point as a **WSGI callable**. FastAPI is **ASGI**, so `app.main:app` cannot be assumed to work as that WSGI entry point. First ask the host whether it supports a persistent Uvicorn process behind its web server. If it does, prefer the native ASGI path. Confirm process supervision, proxy routing, HTTPS headers, and restart behavior before deployment.

## WSGI fallback proof of concept

For Passenger/WSGI, the repository includes `passenger_wsgi.py` with `application = ASGIMiddleware(app)` and pins the small pure-Python `a2wsgi` adapter in `requirements.txt`. In CloudLinux Setup Python App, set **Application root** to the backend directory, **startup file** to `passenger_wsgi.py`, and **entry point** to `application`. An isolated local PoC with `a2wsgi==1.10.10` passed `GET /health` (200), `GET /docs` (200), invalid preview (422), and a valid preview with mocked Crossref/OpenAlex (200, `verified_match`). It did not exercise CloudLinux Passenger, external APIs, restart behavior, or load. WSGI bridging also loses native ASGI concurrency benefits.

## Approval gate and smoke checks

No dependency has been installed on cPanel and no server configuration has changed. After approval, create a separate test application and virtual environment; install only the base requirements, select the chosen ASGI path or WSGI adapter, and check `/health`, `/docs`, and one preview. Verify application logs, memory/process usage, timeouts, and rollback before switching traffic. Retrieval can make up to four sequential metadata requests with an 8-second timeout setting, so a slow provider may hold a WSGI slot for tens of seconds; measure this under the host's LVE limits.

Sources: [CloudLinux Python Selector](https://docs.cloudlinux.com/cloudlinuxos/lve_manager/), [CloudLinux Passenger requirement](https://docs.cloudlinux.com/cloudlinuxos/cloudlinux_os_components/), [FastAPI ASGI deployment](https://fastapi.tiangolo.com/deployment/manually/), [a2wsgi ASGI-to-WSGI adapter](https://pypi.org/project/a2wsgi/).
