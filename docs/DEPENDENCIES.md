# Dependencies

All installed by `Install.cmd` into the program's own environment (`.venv`); nothing is installed system-wide
except Python itself.

| Package | Version | Used for |
|---|---|---|
| Python | 3.11+ (tested 3.12.10) | runtime |
| playwright | 1.60.0 (+ Chromium) | driving the Barchart pages |
| pydantic | >= 2.6 | configuration validation |
| PyYAML | >= 6.0 | `config/*.yaml` |
| exchange_calendars | >= 4.5 | NYSE trading days, holidays, early closes |
| fastapi, uvicorn | >= 0.110 / 0.29 | local dashboard and API (127.0.0.1 only) |
| jinja2 | >= 3.1 | FastAPI dependency |
| httpx | >= 0.27 | optional phone/webhook notifications |
| psutil | >= 5.9 | CPU and memory on the dashboard |
| pystray, Pillow | >= 0.19 / 10 | system-tray icon |
| pytest | >= 8 | tests |
| win11toast (optional) | >= 0.35 | native Windows notifications |

No developer-controlled server, cloud service or paid subscription is used. The dashboard listens only on
127.0.0.1 and refuses write requests from other websites.
