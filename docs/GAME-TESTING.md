# Testing dictation in games

Three levels. A game only counts as **Verified** in the Games tab after level 3.

## 1. The window test (no game, no account, about a minute)

`scripts/game_test/run.sh` runs on a Steam Deck. It starts a hidden gamescope (the
compositor of Game Mode), puts a game-like window in it, and sends dictations
through Aura's real game code. The window reports what arrived: the text, every
Enter, and whether a game that looks at the keyboard once per frame saw the keys.

    scripts/game_test/run.sh proton games    # every game in games.tsv, by its own rule
    scripts/game_test/run.sh sdl2 texts      # symbols, accents, Cyrillic, long messages
    scripts/game_test/run.sh glfw repeat     # 40 messages in a row
    XKB_DEFAULT_LAYOUT=es scripts/game_test/run.sh sdl2 say "¿Mañana? 5€"   # a Spanish keyboard

| Window | Stands for |
|---|---|
| `proton` | Windows games: most MMOs, Marvel Rivals, Overwatch 2, Palworld |
| `sdl2`, `sdl3` | Linux games: Dota 2, Counter-Strike 2, Team Fortress 2, Terraria, Factorio |
| `glfw` | Java games: Minecraft, Project Zomboid |

The Windows window has to be built once, anywhere with podman, and copied next to
`run.sh`:

    podman run --rm -v ./scripts/game_test:/w debian:stable-slim sh -c "apt-get update &&
      apt-get install -y --no-install-recommends gcc-mingw-w64-x86-64 &&
      x86_64-w64-mingw32-gcc -O1 -mwindows -o /w/window_proton.exe /w/window_proton.c"

The script gives the window each game's name and Steam number itself. Whether the
real game carries them is part of level 3. The list also holds two programs that are
no games (Discord added to Steam, and Steam): Aura must leave those to normal typing.

Run it after any change to `linux_game_chat.py`, `injector.py` or
`portal_keyboard.py`. It proves how keys and pastes reach a window. It cannot show
that a game's own chat box accepts a paste.

Known gap (2026-12-27): with a Cyrillic keyboard layout (Russian, Ukrainian, Bulgarian,
Serbian, Belarusian) and no Latin one beside it, Windows games under Proton get no paste
in Game Mode. Linux games and other layouts do.

## 2. The list

Popularity: Steam players online on 2026-12-27, plus the large MMOs outside Steam.
"Chat key" is the game's default. All of them pass level 1 except Minecraft, which has no
Steam number: Aura types there as in any other window.

| MMO | Chat key | Aura does | Needs for level 3 | Its own rule on key-press tools |
|---|---|---|---|---|
| World of Warcraft | Enter | opens, pastes, sends | subscription or free trial | **Unclear.** Bans unauthorized software that "changes and/or facilitates the gameplay or other functionality" ([EULA 1.C](https://www.blizzard.com/en-us/legal/fba4d00f-c7e4-4883-b8b9-1b4500a402ea/blizzard-end-user-license-agreement)) |
| Final Fantasy XIV | Enter | opens, pastes | skip: its rules | **Forbids.** "The use of third-party tools is strictly prohibited" ([Square Enix](https://na.finalfantasyxiv.com/lodestone/topics/detail/36c4d699763603fadd2e61482b0c5d56cb2e4547)) |
| Old School RuneScape | always open | pastes; its chat takes none | skip: its rules | **Forbids.** No software that "generates mouse clicks or key presses" ([Jagex](https://legal.jagex.com/docs/rules/macro-and-client-features-not-permitted)) |
| Warframe | T | pastes | free account | **Unclear.** Bans "automation programs that interact with the Services in any way" ([EULA](https://www.warframe.com/eula)) |
| The Elder Scrolls Online | Enter | opens, pastes | skip: its rules | **Probably forbids.** Staff: no "bots, scripts, automation tools, or unapproved third-party software" ([forum](https://forums.elderscrollsonline.com/en/discussion/678078)) † |
| Guild Wars 2 | Enter | pastes | free account | **Allows macros,** unless they give "an unnatural advantage over other players" ([ArenaNet](https://help.guildwars2.com/hc/en-us/articles/360013762153)) † |
| Albion Online | Enter | opens, pastes | free account | **Unclear.** Bans "software playing in place of the player (such as scripts or bots)" ([EULA 13.3](https://store.steampowered.com/eula/761890_eula_0)) |
| EVE Online | click | pastes | free account | **Unclear.** Bans third-party software that would "change how the Game is played", and macros that speed up earning items, money or rank ([EULA 6](https://store.steampowered.com/eula/8500_eula_0)) |
| Lost Ark | Enter | pastes | free account | Not read ([Amazon Games](https://www.amazon.com/gp/help/customer/display.html?nodeId=GK4QHHHAC82SQTS8) did not load) |
| Star Wars: The Old Republic | Enter | pastes | free account | **Unclear.** Bans "'auto' software programs, 'macro' software programs" ([rules](https://www.swtor.com/legalnotices/rulesofconduct)) |

| Other | Chat key | Aura does | Needs for level 3 | Its own rule on key-press tools |
|---|---|---|---|---|
| Counter-Strike 2 | Y, U for team | pastes | free on Steam, offline against the game's own bots | **Unclear.** Steam's agreement, below |
| Dota 2 | Enter | pastes | free on Steam, offline against the game's own bots | **Unclear.** Steam's agreement, below |
| Team Fortress 2 | Y, U for team | pastes | free on Steam, offline against the game's own bots | **Unclear.** Steam's agreement, below |
| Path of Exile 2 | Enter | opens, pastes | account | **Allows** a macro started by hand that does one thing: "sending a single chat message or command counts as one action" ([GGG](https://www.pathofexile.com/developer/docs)) |
| Marvel Rivals | Enter | pastes | free account | **Unclear.** Lists "AutoHotkey, etc." and hardware macros as prohibited while the game runs ([list](https://www.marvelrivals.com/guide/20250226/41348_1214569.html)) |
| Overwatch 2 | Enter | pastes | free account | As World of Warcraft ([EULA 1.C](https://www.blizzard.com/en-us/legal/fba4d00f-c7e4-4883-b8b9-1b4500a402ea/blizzard-end-user-license-agreement)) |
| War Thunder | Enter | pastes | free account | **Unclear.** Bans tools "that automate gameplay", such as bots and macros ([Gaijin](https://legal.gaijin.net/codeofconduct)) |
| Terraria | Enter | pastes | bought game, single player | No rule of its own found; Steam's applies |
| Palworld | Enter | pastes | bought game, own world | Its own not found; Steam's applies |
| Minecraft (Java) | T | types | bought game, own world | No rule on macros or bots found; allows "modifications, tools, or plugins" ([EULA](https://www.minecraft.net/en-us/eula)) |

The last column was read on 2026-12-27 and quotes the publisher. None of these texts
mentions dictation, so "unclear" means the wording could be read against a tool that
presses keys. † The page refuses automated reading; the words come from a search
result, so read it once by hand before relying on it.

Any game started through Steam also falls under
[Steam's agreement, 4.C](https://store.steampowered.com/subscriber_agreement/), whatever its
row says: no "scripts, bots, macros, or other non-human-controlled systems".

Next in line: Dune: Awakening, Fallout 76, Black Desert and Where Winds Meet. Valve
rates the last two "Unsupported" on the Deck; players report that they run.

Destiny 2, Rust, PUBG, Apex Legends and MapleStory do not run on Linux, mostly
because of their anti-cheat.

## 3. In the real game (about two minutes each)

The account's owner plays: they press the keys and speak, and a script at most reads
what arrived. A script that plays could cost them the account, on Steam offline too.
Where the last column says "Forbids" or "Probably forbids", Aura itself could: skip the
game.

Use an account that is already signed in. Stay offline, in your own world or in a
party or guild channel nobody else reads: never send test text to strangers.

1. In Game Mode, open the chat box with the game's key and dictate "need one more
   tank, inc two minutes". The text is in the box, once and complete.
2. Send it, open chat again and dictate a second time without touching the keyboard.
3. Dictate a sentence with an accent and a symbol: "Señor, 50% off".
4. Dictate something longer than the chat holds. Note where the game cuts it.
5. Close chat and press the movement keys: nothing is stuck, and no letter was
   taken as a command.
6. Repeat step 1 on the desktop (KDE), where keys take another route.

Write down the game version, Proton version, the chat key, whether paste works, the
limit, and a screenshot of the chat box. If Aura should open chat or send by itself,
add a `GameProfile`; if paste fails, add the game to `TYPE_PROFILES`. Marking a game
Verified is the owner's decision.
