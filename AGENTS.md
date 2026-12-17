## Before a Patchbay release

Before creating a stable `vX.Y.Z` tag, update the changelog for that version.
Write `docs/release-notes/vX.Y.Z.md` with a title and body, prepend the highlights
to `app/src/shared/releases.ts`, and add their English and Simplified Chinese
copy and icons as described in [Packaging](docs/PACKAGING.md).

After setting the version in `app/package.json`, run `npm run check:changelog`
and `npm run build` from `app/`. Preview **What’s new** from the version button
in the bottom bar. The release workflow repeats the check using the tag.
