# Repository publication decision

## Verified state

`feat/citation-verification` is hosted in the public GitHub repository. Commit `737cfd8` added 13 API response cache files under `data/.evaluation_cache/` and remains reachable from `origin/feat/citation-verification`, `origin/fix/author-matching`, and **`origin/main`**. Pull request #1 merged the feature branch into `main` at `ed631bf`. The cache files total 4.51 MB and include author affiliation email addresses. Pattern scans found no private keys, API tokens, or assigned credentials. The staged snapshot excludes these files from Git while retaining local copies.

The branch also contains five `data/reference/` CSV files. Two training/pair files total about 4 MB; the independent-publications file has one email-like value in `authors`. The exclusion files record source filenames and columns, but do not prove that every training source was included. The owner decided to keep all five reference CSVs outside the public repository; they are ignored and removed from the index without deleting local copies. Evaluation candidates carry DOI, OpenAlex ID, source URL, modification type, and review provenance. The evaluation files and final reports remain tracked after a content audit found no email or credential patterns; bibliographic author names and review notes remain public.

## Remote impact audit

The remote currently has `feat/citation-verification`, `fix/author-matching`, `main`, and `master` heads. The first three contain `737cfd8`; no remote tags were found during the earlier audit. GitHub reports a public repository and pull request #1 has since merged into `main`. The default branch was `master` at the earlier audit; recheck it before future PRs. The unauthenticated API cannot show collaborators or branch protection (HTTP 401), and it cannot reveal existing clones. The owner must confirm those before any rewrite.

## Proposed procedure — approval required before execution

1. Agree on the exact removal paths: `data/.evaluation_cache/` and `data/reference/`. Keep the 50-case evaluation files, final reports, source, tests, and the trusted small ML artifact. Freeze writes to all three affected branches and coordinate with every collaborator, CI job, and deployment clone.
2. Preserve the current code and cleanup snapshot. Back up the remote refs and create a **separate isolated clone** containing the intended code snapshot. Do not rewrite this working directory or delete the local cache/reference files. Record the old SHAs for all three affected remote heads.
3. In the isolated clone, run `git-filter-repo` for the two path prefixes across all affected refs. Confirm `master` remains unchanged; confirm the rewritten feature, fix, and `main` histories contain no cache or reference paths, and compare the remaining trees, tests, and model artifact with the intended snapshot.
4. After the owner approves the verified result, update only the three affected remote heads with explicit `--force-with-lease` expectations for their recorded old SHAs. Do not use `--mirror` for the push. Check all remote heads again, have collaborators re-clone or carefully reset, and prevent an old clone from reintroducing the paths.
5. Treat historical exposure as unresolved until GitHub cached views and any other copies are accounted for. GitHub Support may assist with sensitive cached content, but cannot remove other people's clones. Re-run the full suite and a secret/path scan on the final tree after the rewrite.

**No history rewrite or force-push has been performed.** A normal pull request merge already copied `737cfd8` into `main` history. Removing the files from the latest snapshot will not retract them from any of the three public branch histories.

Keep the small trusted model artifact for optional ML shadow mode. Do not publish additional raw API caches. Confirm Python 3.10+ and an ASGI/Uvicorn route before treating cPanel deployment as ready.

References: [GitHub sensitive-data removal](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/removing-sensitive-data-from-a-repository), [OpenAlex data terms](https://openalex.org/transparency), [Crossref metadata reuse](https://www.crossref.org/documentation/retrieve-metadata/).
