# Phase 5B.3 — Backend Supabase Integration, Quota, Guest Trial & History

Dokumen ini menjelaskan implementasi integrasi FastAPI dengan Supabase PostgreSQL pada Phase 5B.3.

---

## 1. Environment Variables (`.env` Server)

Lihat [.env.example](../.env.example) untuk daftar placeholder lengkap (jangan menyalin secret ke Git atau frontend):

| Variabel | Wajib | Deskripsi |
| :--- | :--- | :--- |
| `SUPABASE_URL` | Ya | URL project Supabase (`https://<ref>.supabase.co`). |
| `SUPABASE_PUBLISHABLE_KEY` | Ya (untuk operasi user JWT) | Publishable/anon key project. |
| `SUPABASE_SECRET_KEY` | Ya | Secret/`service_role` key server-only untuk RPC kuota, guest, dan insert history. |
| `SUPABASE_JWT_ALG` | Ya | Default `ES256,RS256` (JWKS). Hanya set `HS256` bila legacy symmetric masih aktif. |
| `SUPABASE_JWT_SECRET` | Opsional | Diperlukan **hanya** jika `SUPABASE_JWT_ALG=HS256`. |
| `SUPABASE_TIMEOUT_SECONDS` | Opsional | Timeout request HTTP ke Supabase (default `5.0` detik). |
| `GUEST_HASH_SECRET` | Ya | Secret acak panjang khusus server untuk HMAC-SHA256 cookie & IP guest. |
| `GUEST_COOKIE_SECURE` | Opsional | Default `true` (wajib HTTPS di produksi). Set `false` hanya untuk dev HTTP lokal. |
| `GUEST_COOKIE_SAMESITE` | Opsional | `lax` (default), `strict`, atau `none` (otomatis memaksa `Secure=true`). |
| `GUEST_COOKIE_MAX_AGE_SECONDS` | Opsional | Umur cookie guest dalam detik (default `2592000` / 30 hari). |
| `TRUSTED_PROXY_IPS` | Opsional | Daftar IP/CIDR reverse proxy tepercaya (dipisah koma). Jika kosong, `X-Forwarded-For` diabaikan. |
| `CORS_ORIGINS` | Opsional | Origin frontend Vue 3 (digunakan pada fase CORS berikutnya). |

---

## 2. Konfigurasi Supabase

1. Pastikan migrasi `supabase/migrations/20261123000000_phase5_auth_quota_schema.sql` sudah dijalankan dan **Database Advisors** menunjukkan `0 errors, 0 warnings`.
2. Pastikan signing key JWT di **Project Settings > JWT Keys** bertipe **ECC (`ES256`)** atau **RSA (`RS256`)**.
3. Isi `SUPABASE_URL`, `SUPABASE_PUBLISHABLE_KEY`, `SUPABASE_SECRET_KEY`, dan `GUEST_HASH_SECRET` pada `.env` server (tidak pernah ke frontend).

---

## 3. Alur Authenticated & Guest

### A. Authenticated (`POST /api/v1/verifications/preview`)
1. Validasi JWT Bearer via JWKS (`app/auth.py`). Token tidak valid/kedaluwarsa ditolak `401`; user anonymous/role salah ditolak `403`.
2. Validasi body `PreviewRequest` (sitasi `1..2000` karakter non-blank, `style` valid) → `422` bila gagal.
3. Panggil RPC `consume_daily_quota(p_user_id)` memakai `SUPABASE_SECRET_KEY` dengan `user_id` dari JWT terverifikasi (**maks 10/hari UTC**, atomik). Gagal koneksi/timeout/konfigurasi bersifat **fail-closed** (`503`) tanpa menjalankan verifikasi. Jika kuota habis → `429 DAILY_QUOTA_EXCEEDED` beserta `reset_at` (tengah malam UTC) dan header `Retry-After`.
4. Jalankan `verify()`.
5. Jika status `verification_unavailable` (atau error tak terduga): panggil RPC idempotent `refund_daily_quota(p_reservation_id, p_user_id)` dan **jangan** simpan ke `verification_history`. Kembalikan `HTTP 200` dengan `PreviewResponse`.
6. Untuk hasil verifikasi normal (`verified_match`, `possible_match`, `metadata_mismatch`, `not_found`): **tidak** ada refund. Simpan ke `public.verification_history` via `service_role`. Jika penulisan history gagal, catat log aman (tanpa citation text, token, atau secret), tidak me-refund kuota, dan set header `X-History-Saved: false`.

### B. Guest (`POST /api/v1/verifications/guest`)
1. Validasi body `GuestPreviewRequest` (sitasi `1..500` karakter non-blank) → `422` bila melebihi 500 karakter.
2. Baca cookie `cmc_guest_trial` bertanda tangan HMAC; jika tidak ada atau tanda tangannya tidak valid, buat token acak baru (client tidak pernah bisa menentukan `reservation_id` atau hash).
3. Ekstrak IP klien (`X-Forwarded-For` hanya dibaca dari kanan ke kiri jika peer langsung berada di `TRUSTED_PROXY_IPS`), lalu hitung `HMAC-SHA256` untuk cookie dan IP.
4. Panggil RPC `reserve_guest_trial(p_cookie_token_hash, p_ip_hash)` (fail-closed `503` bila DB bermasalah):
   - Ditolak `429` jika cookie sudah dipakai (`GUEST_TRIAL_USED`), retry habis (`GUEST_RETRY_LIMIT_EXCEEDED`), batas 3 guest unik/IP/24 jam (`GUEST_IP_LIMIT_EXCEEDED`), atau batas 9 total attempt/IP/24 jam (`GUEST_IP_ATTEMPT_LIMIT_EXCEEDED`).
5. Pasang cookie `cmc_guest_trial` (`HttpOnly`, `Secure`, `SameSite`, `Max-Age`) lalu jalankan `verify()`.
6. Jika `verification_unavailable`: panggil `refund_guest_trial(p_reservation_id)` (maksimal 2 retry per cookie; cookie tetap dikirim agar retry memakai cookie yang sama). Guest **tidak** menyimpan `verification_history`.

---

## 4. Kontrak Error Response

FastAPI membungkus detail error terstruktur pada field `detail`:

```json
{
  "detail": {
    "detail": "Daily verification quota exceeded.",
    "code": "DAILY_QUOTA_EXCEEDED",
    "reset_at": "2026-11-24T00:00:00Z"
  }
}
```

| HTTP Status | `code` | Penyebab |
| :--- | :--- | :--- |
| `401` | `MISSING_AUTH_HEADER`, `MALFORMED_AUTH_HEADER`, `TOKEN_EXPIRED`, `INVALID_SIGNATURE`, `INVALID_CLAIMS`, `INVALID_SUBJECT`, `INVALID_TOKEN` | Header Authorization / JWT invalid atau kedaluwarsa. |
| `403` | `ANONYMOUS_USER_FORBIDDEN`, `FORBIDDEN_ROLE` | User anonymous atau role bukan `authenticated`. |
| `422` | *(standar Pydantic)* | Sitasi kosong, >2000 char (`/preview`), >500 char (`/guest`), atau `style` invalid. |
| `429` | `DAILY_QUOTA_EXCEEDED`, `GUEST_TRIAL_USED`, `GUEST_RETRY_LIMIT_EXCEEDED`, `GUEST_IP_LIMIT_EXCEEDED`, `GUEST_IP_ATTEMPT_LIMIT_EXCEEDED` | Kuota harian atau batas guest trial tercapai. |
| `503` | `SERVICE_MISCONFIGURED`, `DATABASE_AUTH_FAILED`, `DATABASE_UNAVAILABLE`, `AUTH_UNAVAILABLE`, `JWKS_UNAVAILABLE` | Konfigurasi server belum lengkap atau Supabase/JWKS tidak dapat dijangkau (fail-closed). |

---

## 5. Testing & Pertimbangan cPanel

- **Menjalankan test non-ML (mocked, tanpa internet/Supabase nyata):**
  ```powershell
  .\.venv\Scripts\python.exe -m pytest -q tests/test_auth.py tests/test_phase5_integration.py tests/test_health.py tests/test_parser.py tests/test_preview.py tests/test_backend_integration.py tests/test_check_evaluation_overlap.py tests/test_collect_evaluation_data.py
  ```
- **Pertimbangan cPanel (`a2wsgi` / CloudLinux LVE):**
  - `SupabaseClient` menggunakan `httpx.AsyncClient` bawaan (tanpa `supabase-py` atau driver C `psycopg2`) dan dibuat per request (`get_supabase_client`) sehingga aman di worker thread `a2wsgi` tanpa error event loop tertutup maupun koneksi pool menggantung.
  - Tidak ada retry otomatis pada RPC mutasi non-idempotent (`consume_daily_quota`, `reserve_guest_trial`, `insert_verification_history`) agar tidak terjadi double-charge atau penumpukan worker slot LVE.
  - Set `GUEST_COOKIE_SECURE=true` di `.env` produksi HTTPS cPanel dan isi `TRUSTED_PROXY_IPS` sesuai IP proxy hosting jika Apache/Nginx meneruskan header `X-Forwarded-For`.
