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

| MMO | Chat key | Aura does | Needs for level 3 |
|---|---|---|---|
| World of Warcraft | Enter | opens, pastes, sends | subscription or free trial |
| Final Fantasy XIV | Enter | opens, pastes | account (free trial) |
| Old School RuneScape | always open | pastes; its chat takes none, and Jagex forbids key-press software | not recommended |
| Warframe | T | pastes | free account |
| The Elder Scrolls Online | Enter | opens, pastes | bought game |
| Guild Wars 2 | Enter | pastes | free account |
| Albion Online | Enter | opens, pastes | free account |
| EVE Online | click | pastes | free account |
| Lost Ark | Enter | pastes | free account |
| Star Wars: The Old Republic | Enter | pastes | free account |

| Other | Chat key | Aura does | Needs for level 3 |
|---|---|---|---|
| Counter-Strike 2 | Y, U for team | pastes | free on Steam, bots offline |
| Dota 2 | Enter | pastes | free on Steam, bots offline |
| Team Fortress 2 | Y, U for team | pastes | free on Steam, bots offline |
| Path of Exile 2 | Enter | opens, pastes | account |
| Marvel Rivals | Enter | pastes | free account |
| Overwatch 2 | Enter | pastes | free account |
| War Thunder | Enter | pastes | free account |
| Terraria | Enter | pastes | bought game, single player |
| Palworld | Enter | pastes | bought game, own world |
| Minecraft (Java) | T | types | bought game, own world |

Next in line: Dune: Awakening, Fallout 76, Black Desert and Where Winds Meet. Valve
rates the last two "Unsupported" on the Deck; players report that they run.

Destiny 2, Rust, PUBG, Apex Legends and MapleStory do not run on Linux, mostly
because of their anti-cheat.

## 3. In the real game (about two minutes each)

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
