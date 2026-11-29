# Check My Citation API

Backend FastAPI untuk pratinjau verifikasi referensi akademik. Parser menerima `apa` (default), `ieee`, `mla`, `chicago` (Author-Date), `harvard`, dan `vancouver`. Verifikasi rule-based menentukan hasil; model ML v4.1 hanya berjalan dalam shadow mode opsional.

## Menjalankan lokal (PowerShell)

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m uvicorn app.main:app --reload
```

Buka <http://127.0.0.1:8000/docs> untuk Swagger UI atau <http://127.0.0.1:8000/health> untuk health check. Contoh `POST /api/v1/verifications/preview`:

```json
{"citation": "Vaswani, A., et al. (2017). Attention Is All You Need.", "style": "apa"}
```

Field `style` boleh dihilangkan untuk request lama. Response tetap menyediakan `status`, `match_score`, `input`, `best_match`, `comparison`, dan `reasons`, ditambah `identity_assessment` serta `metadata_assessment`. Status publik: `verified_match`, `possible_match`, `metadata_mismatch`, `not_found`, dan `verification_unavailable`. `not_found` bukan bukti referensi palsu.

## ML shadow dan pengujian

Backend dasar tidak memerlukan scikit-learn, pandas, atau joblib. Untuk inference shadow dan seluruh tes ML:

```powershell
python -m pip install -r requirements-ml.txt
$env:CMC_ML_SHADOW="1"
python -m pytest -q
```

Tanpa `CMC_ML_SHADOW=1`, ML tidak melakukan inference dan tidak memengaruhi response. Jika paket atau artefak model tidak tersedia, verifikasi rule-based tetap berjalan. Untuk tes terarah, gunakan `python -m pytest -q tests/test_preview.py tests/test_backend_integration.py`. Tes memakai metadata API mock dan tidak membutuhkan internet.

## Konfigurasi dan hosting

`CROSSREF_CONTACT` dan `OPENALEX_API_KEY` bersifat opsional. Konfigurasi dapat dibaca dari environment atau `.env` lokal; `.env` tidak boleh di-commit. Metadata dicari di Crossref dan OpenAlex dengan timeout; DOI diprioritaskan, kemudian judul dicari bila bukti DOI belum cukup.

FastAPI adalah aplikasi **ASGI** dan kode ini memerlukan Python 3.10 atau lebih baru. Sebelum deploy di cPanel, pastikan paket hosting dapat menjalankan Uvicorn atau menyediakan jalur ASGI yang sesuai. Panduan standar cPanel Application Manager memakai **Passenger/WSGI**, sehingga belum cukup untuk menjalankan `app.main:app` secara langsung. Verifikasi versi Python, dukungan proses/proxy, dan pemasangan wheel pada hosting nyata. ML shadow dapat dibiarkan nonaktif agar deployment dasar tidak membutuhkan paket numerik. Lihat [panduan FastAPI](https://fastapi.tiangolo.com/deployment/manually/) dan [Application Manager cPanel](https://docs.cpanel.net/cpanel/software/application-manager/).

## Autentikasi Supabase, Kuota, History & Kontrak API (Phase 5B.1–5B.4)

- `POST /api/v1/verifications/preview` membutuhkan Bearer JWT Supabase (validasi JWKS `ES256`/`RS256` di `app/auth.py`), menegakkan batas 2.000 karakter dan kuota atomik 10/hari UTC via `app/supabase.py`, serta menyimpan hasil valid ke `verification_history`.
- `POST /api/v1/verifications/guest` melayani verifikasi tamu tanpa login (maks 500 karakter, 1 verifikasi berhasil per cookie `HttpOnly` + maks 2 retry saat provider gagal, batas IP 24 jam, tanpa history).
- Endpoint user terproteksi JWT: `GET /api/v1/me`, `GET /api/v1/quota`, `GET /api/v1/verifications/history`, `GET /api/v1/verifications/{id}`, dan `DELETE /api/v1/verifications/{id}`.
- Kontrak API lengkap untuk developer frontend Vue 3 tersedia di [frontend_api_contract.md](docs/frontend_api_contract.md); detail arsitektur integrasi di [phase5_backend_integration.md](docs/phase5_backend_integration.md).

Untuk memeriksa tipe signing key di Supabase Dashboard: buka **Project Settings > JWT Keys** (atau **Authentication > Signing Keys**). Jika masih legacy symmetric **HS256**, aktifkan fallback eksplisit `SUPABASE_JWT_ALG=HS256` + `SUPABASE_JWT_SECRET` di `.env` server.

Untuk menjalankan seluruh suite non-ML (mocked, tanpa internet/Supabase nyata):

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_auth.py tests/test_phase5_integration.py tests/test_phase5b4_api.py tests/test_health.py tests/test_parser.py tests/test_preview.py tests/test_backend_integration.py tests/test_check_evaluation_overlap.py tests/test_collect_evaluation_data.py
```
