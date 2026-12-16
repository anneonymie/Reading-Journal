# Changelog
Updates to the Reading Journal app. The current app version appears at the bottom of each page. And yes, this too is yaoi. 🍋

## Unreleased

## 0.10.0 (2026-12-15)

- Database upgrade: level 13

### Images
- Work pages: clicking an image opens it in an image viewer. The arrow keys move through every image in the work's journal, and the viewer shows which entry each one came from.
- Image viewer: images can have a caption, written in Markdown.
- Image viewer: images can be tagged with the same tags as works.
- Work pages: starring an image in the image viewer adds it to Highlights at the top of the page. The row scrolls sideways, Show all expands it, and highlights can be dragged into order.
- Image viewer: images can be marked as a spoiler, which blurs them until clicked.
- Image viewer: images can be given content warnings, with the work's content warnings offered first. Adding one the work doesn't have asks whether to add it to the work too.
- Images are blurred by their own content warnings when those are set to blur.
- Added safe mode, switched with the 🔒 next to Add Work. While it's on, every image also has its work's content warnings, except images with the Blur override switch on.
- Edit Tag: content warnings have a Blur switch, to choose which ones blur images.

## 0.9.0 (2026-12-11)

- Database upgrade: level 11
- Library: works are ordered by reading activity: the newest journal entry, status change or progress change. Editing notes, tags or details no longer moves a work to the top.
- Work pages: tags are sorted by category again.
- Work pages: the ↑ button goes to the top of the page, and both jump buttons go there instantly instead of scrolling.
- Tags are now called sub-tags when they sit inside another tag. Tag pages list them under "Sub-tags".
- Tag pages: a linked content warning shows a 🔗 next to its Content warning label, with the number of sub-tags it covers on hover.
- Edit Tag: the 🔗 Link box is unticked while the tag isn't a content warning, and comes back as it was when the box is ticked again.
- Edit Tag and tag pop-ups: the content warning box has the ⚠ symbol next to it.

## 0.8.0 (2026-12-01)

- Database upgrade: level 10

### Status history
- Journal: deleting a status change undoes it, so an accidental Completed no longer counts. A work's only status change can't be deleted.
- Journal: changing the date of a status change moves it accordingly in the journal. Status changes are able to see the previous status in order to report that something changed from X to Y.
- Journal: posting a journal entry with chapter progress on a work that was previously TBR or Paused changes it to Currently Reading.
- Because this changed how status changes affect a work, old status changes whose journal entry was deleted before this version are back in the journal, so they can be deleted for real.

### Tags
- 🔗 Linked Content Warnings! A CW tag can be linked, making every tag inside it automatically a CW too. Toggling the link off takes the CW back off them, except from tags that had CWs turned on manually. This replaces "Apply CW to all its children".
- Work pages: clicking a tag shows its reason, Edit Tag and Remove. Category, parent tag and CW are offered only for Uncategorized tags, and a tag created on a work opens them straight away.
- Edit Tag: typing a tag that doesn't exist in the Parent tag box offers to create it automatically.
- Tag pages: now a tag can be added directly to other works from the "Works with this tag" area instead of manually going to the work's page and adding it there.
- Tag pages: "No description yet" is gone.
- Adding a tag: typing an alias suggests the tag's own name first, *then* the alias (typing "Non-C" offers NonCon, then Non-Consent).
- Work pages: Added more space between the content warnings and the other tags.

### Other
- Work pages: ↑ and ↓ buttons jump to the first and newest journal entries, once the journal is longer than the screen.
- Add/Edit Work: months are listed with their numbers ("04 April"), and typing a month's number, with or without a leading zero picks it. Keyboard warriors rejoice. It's me, I'm a keyboard warrior and I am rejoicing.

## 0.7.0 (2026-11-30)

- Database upgrade: level 8

### Colors
- Light mode: the pink used for buttons and links is slightly brighter, closer to the notebook logo.
- The red used for deleting and content warnings is closer to orange, so it's easier to tell apart from the pink. In dark mode it is also stronger, and text on red buttons is dark instead of white.
- Journal: `code` has a lighter background with a thin border, so it stands out from the text around it.

### Appearance/behavior
- Journal: the date box shows seconds, so entries from the same minute can be put in order. The year is limited to 4 digits.
- Add/Edit Work: pressing Enter in a creator, alternate title, publisher or source link moves to the next box, adding one if needed, instead of saving the page. Ctrl + Enter saves the page.
- Add/Edit Work: I'm lazy, so now pasting several lines into a creator, alternate title, publisher or source link fills one box per line, up to 10.
- Edit Tag: the boxes for new aliases are narrower, and work like those on Add/Edit Work for Enter (new alias), Ctrl + Enter (save changes) and pasting several lines (hurrah).
- Edit Tag: removing an alias that works are tagged with asks what should happen to them: keep just the main tag, make the alias a child tag of its own, or remove the tag from them.
- Edit Tag: each alias has a Show on works tick box. Unticked, works tagged by it show just the tag, like "Non-Consent" instead of "NonCon (Non-Consent)". The library can still find them by the alias, and ticking it again brings it back. Aliases start ticked.
- Edit Tag: Changed "Inside" to "Parent tag", and changed the dropdown to have the same appearance as the Tags box on a work's page.
- Edit Tag: the content warning tick box now says "Make this tag a Content Warning".
- Tags page: each category has a drag handle next to its name, to show that categories can be dragged into a new order.
- Tag: the list of works is now headed "Works with this tag". The question before deleting a tag says how many works it will be removed from.
- Work: typing a tag the work already has shows it grayed out as "Already tagged". Picking it briefly highlights the tag.
- Edit Tag: saved aliases are listed with their number of works, a Rename button and an × to remove them. Renaming an alias carries through to its works, so fixing a typo no longer takes the alias off them.

### 🐞
- The default content warnings "Explicit sex" and "Sexual assault" are now "Explicit Sex" and "Sexual Assault", like other tags.


## 0.6.0 (2026-11-21)

- Tag pages: aliases can be added and removed in Edit Tag. Typing an alias anywhere finds its tag.
- Tag pages: adding an alias that is already a tag of its own offers to merge the two. When this happens, Works, aliases and the child tags move over to the new tag, and a content warning carries across. Merged works keep showing the name they had, but as an alias to the new tag (eg. `Yaoi` becomes `Yaoi (Boys' Love)`.
- Work pages: a tag added by an alias shows both names, like "M/M (Boys' Love)". Its pop-up links to the works tagged with that alias.
- Tag suggestions: an alias match shows "aka" and the tag's name, and adds the tag by that alias. A child tag's parent is suggested straight after it.
- Library: filtering by an alias shows only the works tagged with that alias. Aliases on a tag's page link to these lists.
- New starter category, Original Language: Japanese, Chinese, Korean and English.
- Tag pages: a new Inside box in Edit Tag puts a tag inside another one. Putting a tag inside a content warning asks whether to mark it as one too.
- Tag pages: content warnings no longer pass automatically to the tags inside them. A content warning's page has an "Apply CW to all its children" button, which asks first and lists the tags it will change.
- Library: filtering by a tag also shows works tagged with any tag inside it.
- Database now level 7. The first time this version starts, it saves a backup in `journal-data/backups` before updating.

## 0.5.0 (2026-11-19)

- Tags! Works can be tagged from the Tags box on their page, by picking a suggestion or creating a new tag with Enter. Suggestions include other names for a tag (typing "yaoi" finds Boys' Love), allow for typos, and offer tags often used together.
- Work pages: clicking a tag sets its category, marks it as a content warning, or adds a note on why it applies to that work.
- Content warnings are listed separately from the other tags on a work's page.
- New Tags page, linked at the top: every tag grouped by category, with each category's description. Categories can be renamed, recolored, described, added, deleted and dragged into a new order.
- Each tag has its own page with its description, other names, the works that use it, and a link to show them in the library.
- The library can show just the works with one tag.
- New journals come with a starter set of about 230 tags in nine categories, using names familiar from Goodreads, AO3, AniList and MangaUpdates. Existing journals get them on upgrade.

## 0.4.0 (2026-11-10)

- Implemented drag-and-drop to reorder images. In Javascript, all things are possible. 
- Edit Journal Entry: new images appear alongside the saved ones and can be placed anywhere among them before saving.
- Edit Journal Entry: a red × removes an image straight away instead of a Remove tick box. 
- Work pages: notes show as formatted text, with an Edit button to change them, like journal entries.
- Work pages: Edit Details is now a button to the right of the title.
- Work pages: the cover is larger in a wide browser window.
- New Credits page, linked from the footer, lists the logo, font and other borrowed work with their licenses.

## 0.3.0 (2026-10-25)

- New `dev.bat` for working on the app: it opens the sample journal and restarts by itself when the code changes, so there's no need to restart it by hand.
- Journal: horizontal lines (`---`) are now a subtle gray.
- Journal: a "You can use Markdown to format your entry" reference under the new entry box and on Edit Journal Entry, showing how to bold, italicize and more.
- Journal: images can be put in order with arrow buttons before posting, and on Edit Journal Entry.
- Work pages: Notes, Review and Details are always open.
- Work pages: the year it started publishing appears after the title, like "Wolf in the House (2017)".
- Work pages: "Status" is now "Reading status", here and on Add Work, so it isn't mixed up with publishing status.
- Work pages: changing the reading status to TBR asks whether to reset progress to 0.
- Work pages: "+ Add images" button label.
- Add/Edit Work: alternate titles are added one per box, with "+ Add another title".
- Add/Edit Work: a work can have several publishers, with "+ Add another publisher". Existing publishers carry over.
- Add/Edit Work: source links are now one list. Paste a link from AniList, MangaUpdates or AO3 and the journal works out which site it's from. Links have to be whole links now, not just the ID number.
- Add/Edit Work: Title and Format are marked with a red asterisk as required.
- Database now level 4. The first time this version starts, it saves a backup in `journal-data/backups` before updating.
- Add/Edit Work: Started and Ended have a year box and month list instead of free text, and Ended can't be before Started.
- Edit Journal Entry: renamed from "Edit entry". "+ Add images" now sits inside the Images box. Progress reads "[ ] of 55 chapters" (or "of ?" with no total). The date box is narrower.

## 0.2.0 (2026-10-23)

- Changelog page no longer shows an empty "Unreleased" section when there's nothing new yet.
- Work pages: description now sits at the top under the creators.
- Work pages: moved alternate titles into Details. 
- Work pages: removed comma from creators line.
- Add/Edit Work: Creators are now added one person at a time. Added boxes for Writer, Artist, both, or neither. Creator entries now properly combine multiple roles. When no roles are selected, nothing appears in the parentheses.
- Edit Work: replaced "Remove cover" tick box with red X on cover image. Same functionality, but clearer.
- Marking a work Completed now sets its progress to the full length, when the total is known.
- Reworked work progress adjustments via journal entries: before, editing entries updated progress. There were too many edge cases complicating this functionality, though, so now editing journal entries no longer effects work progress.
- Database now level 3. 📢

## 0.1.0 (2026-10-23)

The first numbered version of the journal. It can already:

- Keep a library of manga, novels and fanfic, with covers, authors and artists, other titles, and links to AniList, MangaUpdates and AO3.
- Hold a journal for each work: posts written in Markdown, with images and reading progress.
- Track reading status (reading, paused, completed and so on), with a choice to reset progress when status is changed from Complete to In Progress.
- Store a rating, a review and private notes for each work.
- Filter the library by status.
- Works from phone over home Wi-Fi.

Other goodies:

- Added a notebook logo at the top of every page and on the browser tab. on wednesdays we wear pink
- Added a footer with major links + this changelog and the version number.
- Clarified message clearer message that shows when the library has no works yet.
- Step-by-step instructions in the README for restoring a backup and moving journal to a new computer.
- Implemented better updates. When a new version of the journal needs to change how  data is stored, it first saves a copy of  journal in `journal-data/backups`, then updates it automatically. Ideally this means the data remains untouched if something goes wrong.
- Added app version control: if the journal was last opened by a newer version of the app, an older version refuses to open it rather than risk damaging it.
