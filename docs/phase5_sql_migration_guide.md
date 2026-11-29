# Phase 5B.2 (Revised v2) — PostgreSQL Schema, RLS & Atomic Quota Migration Guide

**File Migrasi:** `supabase/migrations/20261123000000_phase5_auth_quota_schema.sql`
**Status:** Direvisi berdasarkan audit kedua; **belum dieksekusi** ke project Supabase.

---

## 1. Struktur Tabel, Grants & Kebijakan RLS (Least Privilege)

Seluruh 5 tabel mengaktifkan RLS dan mencabut hak default (`REVOKE ALL ... FROM PUBLIC, anon, authenticated`) sebelum memberikan grant minimal:

| Tabel | Fungsi | Grants `authenticated` | Grants `service_role` | Kebijakan RLS (`authenticated`) |
| :--- | :--- | :--- | :--- | :--- |
| `public.profiles` | Profil minimal user (`display_name`), dibuat oleh trigger `handle_new_user()` dan `updated_at` oleh `set_updated_at()`. | `SELECT`, `UPDATE (display_name)` | `ALL` | `SELECT`, `UPDATE` hanya jika `(select auth.uid()) = id` (+ `WITH CHECK`). |
| `public.verification_history` | Riwayat verifikasi user (immutable). | `SELECT`, `DELETE` | `ALL` | `SELECT`, `DELETE` hanya jika `(select auth.uid()) = user_id`. `INSERT` dicabut dari client. |
| `public.daily_usage_quotas` | Counter kuota harian UTC (maks 10/hari). | `SELECT` | `ALL` | `SELECT` hanya jika `(select auth.uid()) = user_id`. Mutasi hanya melalui RPC `service_role`. |
| `public.quota_reservations` | Ledger reservasi kuota harian per percobaan. | *Tidak ada* | `ALL` | RLS aktif tanpa policy client (backend-only). |
| `public.guest_trials` | Ledger append-only per percobaan guest (`id` unik per attempt). | *Tidak ada* | `ALL` | RLS aktif tanpa policy client (backend-only). |

---

## 2. Pencegahan Bypass Kuota & History Palsu

- `consume_daily_quota(p_user_id)` dan `refund_daily_quota(p_reservation_id, p_user_id)` dicabut dari `PUBLIC`, `anon`, dan `authenticated`, serta hanya diberikan `EXECUTE` ke `service_role`. FastAPI mengisi `p_user_id` murni dari JWT tervalidasi (`AuthenticatedUser.id`).
- `public.verification_history` mencabut hak `INSERT` dari client; hanya backend (`service_role`) yang boleh menulis setelah verification engine selesai.
- `public.profiles` membatasi hak `UPDATE` pada kolom `display_name` saja (`GRANT UPDATE (display_name)`), sehingga client tidak dapat memanipulasi `id`, `created_at`, atau `updated_at`.
- Seluruh 6 fungsi (`handle_new_user`, `set_updated_at`, `consume_daily_quota`, `refund_daily_quota`, `reserve_guest_trial`, `refund_guest_trial`) memakai `SECURITY DEFINER SET search_path = ''` dengan nama objek ber-schema (`public.*`).

---

## 3. Alur Atomic Quota Reservation & Idempotent Refund

1. `consume_daily_quota(p_user_id)` memakai `#variable_conflict use_column` dan `ON CONFLICT ON CONSTRAINT pk_daily_usage_quotas` (mencegah ambiguitas PL/pgSQL terhadap kolom output `quota_date`/`used_count`) untuk menjalankan `INSERT ... DO UPDATE SET used_count = used_count + 1 WHERE used_count < 10`, lalu membuat baris baru di `public.quota_reservations` dengan `reservation_id` unik dalam satu transaksi PostgreSQL.
2. `refund_daily_quota(p_reservation_id, p_user_id)` hanya mengubah baris dengan `id = p_reservation_id AND user_id = p_user_id AND status = 'reserved'` menjadi `'refunded'` dan mengurangi `used_count` pada `quota_date` asli reservasi (aman terhadap pergantian tanggal UTC dan aman dari refund ganda).

---

## 4. Kebijakan & Alur Guest Trial (Per-Attempt Immutable Ledger)

### Kebijakan Eksplisit
- **1 verifikasi berhasil per cookie:** Partial unique index `uq_guest_trials_active_cookie` menjamin satu `cookie_token_hash` maksimal memiliki **1 baris** berstatus `'reserved'`.
- **Maksimal 2 retry saat kedua provider gagal:** Total percobaan per cookie maksimal **3 attempt** (1 percobaan awal + maksimal 2 retry ketika status sebelumnya `'refunded'`). Pada percobaan ke-4 (retry ke-3), `reserve_guest_trial` menolak dengan `reason = 'retry_limit_exceeded'` sehingga API dapat memberi penolakan jelas (`429`) tanpa menganggap kegagalan provider sebagai verifikasi berhasil.
- **Pemisahan batas guest unik vs batas request aktual per IP / 24 jam:**
  - **Batas guest unik (`ip_limit_exceeded`):** Maksimal **3 cookie unik** berstatus `'reserved'` per `ip_hash` dalam 24 jam terakhir (melindungi pengguna NAT kampus/kantor agar tidak langsung saling memblokir).
  - **Batas request aktual (`ip_attempt_limit_exceeded`):** Maksimal **9 total baris attempt** (`'reserved' + 'refunded'`) per `ip_hash` dalam 24 jam terakhir (mencegah spam retry tanpa batas dari satu IP saat provider eksternal bermasalah).

### Keamanan Concurrency & Refund Terlambat
- Setiap attempt membuat **baris baru dengan `id` (`reservation_id`) unik** — ID lama tidak pernah dipakai ulang.
- `reserve_guest_trial` mengambil advisory lock dalam urutan hierarki tetap (`(1, hashtext(p_cookie_token_hash))` lalu `(2, hashtext(p_ip_hash))`) sehingga bebas deadlock dan aman terhadap race condition.
- `refund_guest_trial(p_reservation_id)` hanya mengubah baris dengan `id = p_reservation_id AND status = 'reserved'` menjadi `'refunded'`. Refund yang terlambat untuk `R1` tidak dapat memengaruhi percobaan baru `R2`.

---

## 5. Tabel Simulasi Skenario Guest Trial

| Skenario | Urutan Kejadian | Status DB (`guest_trials`) | Hasil `reserve` / `refund` | Alasan & Respons API (Fase 5B.3+) |
| :--- | :--- | :--- | :--- | :--- |
| **1. Guest pertama berhasil** | Request 1 (`C1`, `IP1`) → provider OK | Baris `R1 (C1, IP1, reserved)` | `reserve` → `allowed=true, id=R1` | `200 OK` hasil verifikasi. Request lanjutan dengan `C1` ditolak `cookie_used` (`429`). |
| **2. Provider gagal dua kali (retry 1 & 2 diizinkan)** | Attempt 1 (`R1`) gagal → refund (`R1=refunded`); Retry 1 (`R2`) gagal → refund (`R2=refunded`); Retry 2 (`R3`) masuk | `R1 (refunded)`, `R2 (refunded)`, `R3 (reserved)` | `R1` & `R2` refunded (`true`); `reserve` Retry 2 → `allowed=true, id=R3` | `R1` & `R2` mengembalikan `200 verification_unavailable` (tidak dihitung berhasil). Retry 2 mendapat `id=R3` baru. |
| **3. Retry ketiga ditolak** | `R3` juga gagal → refund (`R3=refunded`, total 3 refunded); Retry 3 (`C1`) masuk | `R1, R2, R3` semuanya `refunded` (`v_cookie_refunded = 3`) | `reserve` → `allowed=false, reason='retry_limit_exceeded'` | Ditolak `429` dengan kode jelas (`GUEST_RETRY_LIMIT_EXCEEDED`); tidak dihitung berhasil. |
| **4. Dua request konkuren cookie sama** | Request A & B (`C1`, `IP1`) bersamaan | A dapat lock `(1, C1)` dulu → insert `R1 (reserved)`; B menyusul baca `v_cookie_reserved=1` | A: `allowed=true, id=R1`; B: `allowed=false, reason='cookie_used'` | Ditambah proteksi `uq_guest_trials_active_cookie`, hanya tepat 1 request yang lolos (`200`), satunya ditolak (`429`). |
| **5. Refund terlambat** | `R1` sudah `refunded`, lalu Retry `R2 (reserved)` sedang berjalan; callback terlambat memanggil `refund_guest_trial(R1)` | `R1 (refunded)`, `R2 (reserved)` | `refund_guest_trial(R1)` → `false` (0 baris ter-update) | `R2` tetap `reserved` dan tidak ikut ter-refund karena ID terpisah. |
| **6. Batas IP tercapai (NAT kampus)** | `C1, C2, C3` dari `IP1` berhasil (`3 reserved`); lalu `C4` dari `IP1` mencoba dalam 24 jam | 3 cookie unik `'reserved'` pada `IP1` | `reserve(C4, IP1)` → `allowed=false, reason='ip_limit_exceeded'` | `C4` ditolak `429` sampai jendela 24 jam lewat (atau bila 9 total attempt tercapai → `ip_attempt_limit_exceeded`). |

---

## 6. Risiko Tersisa & Validasi

- **Validasi tanpa DB nyata:** Eksekusi migrasi pada PostgreSQL nyata, pemeriksaan `Supabase Database > Advisors`, dan uji konkurensi nyata belum dilakukan (CLI/DB lokal tidak tersedia dan eksekusi ke Supabase dilarang pada tahap ini).
- **Retensi tabel:** Baris append-only `guest_trials` dan `quota_reservations` (>30 hari) serta `verification_history` (>180 hari) belum memiliki pembersihan otomatis karena tanpa worker permanen.
