# Phase 4E — Validasi Backend

## Ruang lingkup

Modul yang diperiksa: `app/verification.py`, `app/metadata.py`, `app/schemas.py`, `app/routes.py`, `app/main.py`, serta tes terkait. Tidak ada perubahan kode produksi, model ML, threshold, dataset, atau endpoint pada fase ini. Evaluasi 50 pasangan memakai `data/evaluation_pairs_v1.csv` secara offline dan **tidak** menjalankan candidate retrieval.

## Full test suite

Perintah: `py -m pytest -q`.

| Tahap | Passed | Failed | Skipped | Keterangan |
| --- | ---: | ---: | ---: | --- |
| Run awal setelah integration test ditambahkan | 131 | 6 | 0 | Enam parameter style pada satu tes parser menuntut tepat enam field respons lama. Phase 4D memang menambahkan dua field opsional. |
| Run final setelah assertion kontrak tes diperbarui | 137 | 0 | 0 | Semua tes backend lulus. |

Kegagalan awal adalah **tes kontrak yang usang**, bukan kegagalan parser atau bug produksi. `tests/test_parser.py` kini memeriksa bahwa seluruh field lama tetap ada dan dua field baru valid. Satu `StarletteDeprecationWarning` terkait integrasi TestClient/httpx muncul pada kedua run; tidak menyebabkan kegagalan. Tidak ditemukan kegagalan environment lain.

## Integration test endpoint dengan API mock

`tests/test_backend_integration.py`: **11 passed, 0 failed**. Semua respons Crossref/OpenAlex memakai `httpx.MockTransport`; tidak ada request internet. Skenario yang diuji melalui endpoint `/api/v1/verifications/preview`:

| Skenario | Hasil publik yang diharapkan |
| --- | --- |
| DOI benar, metadata cocok | `verified_match`, identity `same` |
| DOI salah, title search menemukan karya yang dimaksud | `metadata_mismatch`, identity `same` |
| Tahun sitasi salah | `metadata_mismatch`, identity `same` |
| Penulis sitasi salah | `metadata_mismatch`, identity `same` |
| DOI menuju publikasi lain tanpa kandidat judul yang benar | `metadata_mismatch`, identity `different` |
| Judul mirip tetapi kandidat berbeda | `not_found`, identity `different` |
| Metadata sumber tidak lengkap | `possible_match`, identity `uncertain` |
| Crossref gagal, OpenAlex berhasil | `verified_match`, identity `same` |
| Kedua API gagal | `verification_unavailable`, identity `uncertain` |
| Duplikasi kandidat lintas sumber | Satu `Work` setelah deduplikasi |

Tes tambahan mengunci kontrak request: field hanya `citation` dan `style`, dengan default `style="apa"`. Respons memuat seluruh field lama (`status`, `match_score`, `input`, `best_match`, `comparison`, `reasons`) dan dua field aditif (`identity_assessment`, `metadata_assessment`). Nilai assessment serta lima status publik diperiksa; respons dibaca ulang sebagai JSON. Tes shadow ML dalam full suite memastikan aktivasi atau kegagalan model tidak mengubah respons API.

## Evaluasi identity assessment offline pada 50 pasangan

Setiap baris `data/evaluation_pairs_v1.csv` dibentuk menjadi `Citation` dan `Work`, lalu diproses dengan `compare()` dan `assess_identity()`. Label `1` berarti publikasi sama, label `0` berarti publikasi berbeda. Proses ini menilai **pasangan metadata yang sudah tersedia**, bukan kualitas retrieval Crossref/OpenAlex. Hasil `uncertain` dikeluarkan dari confusion matrix dan metrik; tidak dipaksa menjadi `0` atau `1`.

| Ukuran | Hasil |
| --- | ---: |
| Total pasangan | 50 (30 label `1`, 20 label `0`) |
| Prediksi `same` | 30 |
| Prediksi `different` | 11 |
| `uncertain` / abstention | 9 |
| Coverage keseluruhan | 41/50 = 82% |
| Coverage label `1` | 30/30 = 100% |
| Coverage label `0` | 11/20 = 55% |

Confusion matrix **hanya untuk 41 kasus yang diprediksi**: TN=11, FP=0, FN=0, TP=30. Accuracy=1,00; precision=1,00; recall=1,00; F1=1,00 pada subset tersebut. Tidak ada false positive atau false negative dalam subset yang diprediksi. Kesembilan kasus `uncertain` semuanya berlabel `0`: `eval_026`, `eval_027`, `eval_028`, `eval_029`, `eval_030`, `eval_031`, `eval_035`, `eval_041`, dan `eval_043`. Dua kasus terakhir telah mendapat bukti eksternal pada fase sebelumnya, tetapi heuristik pasangan saat ini tetap abstain.

Angka 1,00 pada subset terpilih **bukan** akurasi seluruh 50 kasus atau akurasi retrieval end-to-end. Dataset kecil, sebagian sitasi dimodifikasi secara sintetis, dan cakupan kelas negatif lebih rendah. Hasil ini tidak dipakai untuk mengubah heuristik atau threshold.

## Temuan dan keputusan merge

- Tidak ada bug implementasi baru yang terungkap oleh tes. Enam kegagalan awal direproduksi sebagai assertion tes parser yang belum mengikuti kontrak respons aditif; tes diperbarui sebelum run final.
- Field assessment opsional dan status publik konsisten pada skenario API mock. Pengujian ini tidak mengukur latensi atau perilaku API eksternal nyata.
- Identity assessment memilih abstain pada sembilan pasangan negatif, termasuk `eval_041` dan `eval_043`. Cakupan kelas negatif 55% adalah risiko utama jika frontend menafsirkan `uncertain` sebagai hasil pasti.
- Status `metadata_mismatch` tetap dapat berarti DOI mengarah ke karya berbeda; frontend perlu membaca `identity_assessment.result` dan alasannya.
- Model v4.1 tetap shadow. Tes membuktikan respons tidak berubah saat shadow aktif atau inference gagal; hasil model tidak dipakai dalam keputusan.
- Audit identifier terdahulu lulus untuk exclusion sources yang tersedia, tetapi kelengkapan seluruh sumber training v4.1 belum terbukti secara independen.

**Rekomendasi:** branch layak dipertimbangkan untuk merge setelah review diff dan koordinasi field aditif dengan teammate frontend. Perlakukan `uncertain` sebagai abstention dan jangan menampilkan metrik subset 41 kasus sebagai akurasi umum. Tidak diperlukan tuning model atau heuristik berdasarkan dataset 50 kasus ini.
