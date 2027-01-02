## Patchbay UI components

Always use an existing component from the SingZ UI kit (`@singz/ui`) when it
fits the task. If the kit lacks the component, create it in the shared UI kit
and use it in Patchbay. Run the `ocd-design-review` skill on every new or
changed component design, including its interactive states and how it fits
at the minimum, default and larger window sizes.

Follow the [SingZ UI design guide](https://github.com/lexasoft123/singz-ui/blob/main/.design-sync/conventions.md)
and its [Jumps check](https://github.com/lexasoft123/singz-ui/blob/main/.design-sync/conventions.md#jumps).
Loading, status messages, errors and retries must keep existing controls under
the pointer. Check their bounds and hit targets throughout the transition,
including with keyboard focus and a scrolled panel. Cover English and Simplified
Chinese. Add a regression test for each jump you fix.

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
