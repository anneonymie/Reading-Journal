# Tag style guide

How tags and their descriptions are written, in the starter packs and in my own journal.

## Names

- Use the name readers already know from AO3, Goodreads, AniList or MangaUpdates. Other names become aliases.
- Title Case: "Slow Burn", "Explicit Sex".
- Plural for kinds of characters ("Witches", "Mob Bosses"), singular for everything else ("Revenge", "Arranged Marriage"). No "(s)".
- "/" between a pair: "Teacher/Student", "Older Top/Younger Bottom".
- If two things share a name, add a word that tells them apart: "Triad" (relationship) and "Chinese Triad" (crime).

## Aliases, sub-tags and CWs

- **Alias:** the same thing under another name, spelling or language (e.g. Yaoi, BL and M/M for Boys' Love).
- **Sub-tag:** a narrower kind of its parent (Danmei inside Boys' Love). Every work in the sub-tag also counts as the parent.
  - A sub-tag usually shares its parent's category: Boxing inside Sports is a Genre, like Sports.
  - Only nest a tag if every work with it really is the parent too. Martial Arts stays out of Sports, because most murim stories aren't about sport. A plot device that shows up in sports stories (Rigged Match) isn't a kind of sports story, so it stands alone.
- **Show on works:** tick it when the alias says something the main tag doesn't ("Cultivation (Xianxia)"). Untick it for spellings and abbreviations ("NonCon").
- **CW:** anything a reader might want warning of before reading. 

## Descriptions

- **Open with a definition**, saying what the thing is. How it shows up in stories comes after.
- Talk about **works**, but the verb can vary: "Works featuring…", "Works where…", "Works in which…". "Stories" is allowed if it's speaking generally about stories, and not the works themselves, or for use to add variety.
- Keep it short: one to three sentences, then bullets if needed.
- **Bullets tell it apart from related tags**, naming them, e.g. "An all-male Harem is a Reverse Harem."
- Write other tags' names exactly as they are, capitalized. They'll become links once descriptions can link to tags.
- **Neutral and factual:** no jokes, judgments or flourishes ("feudal", "tragic"). Describe common portrayals as portrayals, not as facts about real people.
- **Actually there will be jokes** but they will be sparing, so proceed without them for now.
- **Fact-checked:** every fact comes from a real page, recorded as a source.
- **Our own words:** never copied, and no wording taken from Wikipedia or TV Tropes, since their licenses add conditions.
- American spelling. You can pry our freedom units from our cold, dead hands. Also, no em dashes where a comma or colon works.

## Editing the starter spreadsheets

The packs live in `journal/starter_tags.csv` and `journal/starter_categories.csv`.

- **Saving from Excel:** use Save As and choose "CSV UTF-8 (Comma delimited)", not plain "CSV". Plain CSV garbles accented letters like the à in omertà.
- Several aliases in one cell are separated by semicolons: "Yaoi; BL; M/M".
- CW is "yes" or left blank.
- After editing, run `python test_app.py`: it checks for unknown packs or categories, missing parents, loops and names used twice.
