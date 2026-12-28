## Before a Patchbay release

Before tagging any GitHub release, including a prerelease, prepare
`docs/release-notes/<tag>.md` and the matching `<tag>-poster.png`.
Embed the poster once immediately after the opening paragraph, with descriptive
alt text and a link to the full PNG. Follow [Packaging](docs/PACKAGING.md#releasing).
After publishing, check that the image renders on the public release page.

For stable releases, prepend the highlights to `app/src/shared/releases.ts`
and add their English and Simplified Chinese copy and icons.

Lead both **What’s new** and the GitHub release notes with the biggest
user-facing features and updates. Start with the problem a player recognizes
and what they can now hear, play or fix. Give each major change a headline before
listing smaller additions to the same module, routine fixes or credits.
Keep the main headlines visible without scrolling in both languages.
Correct published copy or artwork on the existing release without retagging.

After setting the version in `app/package.json`, run `npm run check:changelog`
and `npm run build` from `app/`. Preview **What’s new** from the version button
in the bottom bar at the minimum window size in English and Simplified Chinese.
Check the first screen before tagging. The release workflow checks the
changelog files again using the tag.
