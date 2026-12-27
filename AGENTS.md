## Before a Patchbay release

Before creating a stable `vX.Y.Z` tag, update the changelog for that version.
Write `docs/release-notes/vX.Y.Z.md` with a title and body, prepend the highlights
to `app/src/shared/releases.ts`, and add their English and Simplified Chinese
copy and icons as described in [Packaging](docs/PACKAGING.md).

Lead both **What’s new** and the GitHub release notes with the biggest
user-facing features and updates. Give each major change a headline before
listing smaller additions to the same module, routine fixes or credits.
Keep the main headlines visible without scrolling in both languages.
Changelog edits alone do not warrant a version bump or a new tag.

After setting the version in `app/package.json`, run `npm run check:changelog`
and `npm run build` from `app/`. Preview **What’s new** from the version button
in the bottom bar at the minimum window size in English and Simplified Chinese.
Check the first screen before tagging. The release workflow checks the
changelog files again using the tag.
