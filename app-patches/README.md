# App patches

Backports of OpenWhispr pull requests that are not released yet, applied to the installed app's `app.asar`.

| Patch | Upstream | What it fixes |
|---|---|---|
| `0001-pr3123-3124-meeting-pause-chunking.diff` | [#3123](https://github.com/OpenWhispr/openwhispr/pull/3123), [#3124](https://github.com/OpenWhispr/openwhispr/pull/3124) (issue [#2998](https://github.com/OpenWhispr/openwhispr/issues/2998)) | Note Recording cut audio every 5 s, often mid word. Chunks now end at the first pause after 5 s (or the quietest point before 12 s for the mic, 20 s for system audio), segments get real times, and chunks are stamped with their capture start. |

Only the `src/` parts of the pull requests are applied. On OpenWhispr 1.12.0 the PRs' own tests pass (chunking 12/12, chunk clock 6/6).

## Use

```
npm i --prefix . @electron/asar@3.2.17     # once
./apply.sh --check                          # build the patched archive, change nothing
sudo ./apply.sh                             # install it (stock copy kept as app.asar.stock)
sudo ./apply.sh --restore                   # go back to the stock app
```

Restart OpenWhispr after installing. To reapply after updates, set the path in `91-openwhispr-app-patches.hook` and copy it to `/etc/pacman.d/hooks/`. A patch already contained in a new release is skipped; one that no longer applies leaves the app stock.

With the patch, Note Recording asks the server for `srt`. The router in `server/router/` answers `srt` itself, writing each line with a leading space as whisper.cpp does, because the app joins segment texts without a separator.
