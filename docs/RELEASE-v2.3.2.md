**GuildModel 2.3.2** lays the blueprint out properly, and makes the interface read and behave the same on Windows, macOS and Linux. The three views are centered and spaced on the page, legal paper holds them at 1:1, and sheet 2 shows the frame before forming for temple marriage. Number fields are no longer crowded by their arrows on Windows or on a Mac, the arrows are the same clear chevrons GuildDraw draws, all three platforms now share one style, one palette, one text size and one typeface, the mouse wheel scrolls a panel without changing whatever value it passes over, and GuildModel can tell you when your copy is old without asking a server.

Thank you to everyone filing issues and keeping the conversation going. For continued support and conversation, please visit our [RootApp Server](https://guild.vision/community) and follow me on [my YouTube channel](https://www.youtube.com/@spectacle-maker).

## New in 2.3.2

**The interface, the same on Windows, macOS and Linux**

- **A number is no longer crowded by its arrows.** On Windows and on a Mac, number fields in 2.3.0 and 2.3.1 ran their numbers into the arrow buttons or cut them off beside them. Those two releases were built with a newer version of Qt (6.11.3), which lays out such fields wrongly; **2.3.2 is built with Qt 6.11.2 again, as every release before 2.3.0 was,** and a test now holds the layout. GuildModel also draws its own arrows now: two stacked chevrons at the right of the field, the same as GuildDraw's, in the same place on Windows, macOS and Linux, where it used to leave them to each platform. Drop-down lists have their chevron too.
- **A slider's field is as wide as its widest number,** measured in the font it is drawn in, and the sliders of one group share one field width, so their ends line up.
- **One look on all three.** GuildModel used to borrow part of its look from each platform: Windows 11's controls and colors on Windows, the Mac's on a Mac. That is what moved the arrows, and it changed scroll bars, spacing and the size of fields from one computer to the next. It now draws its own controls in its own light or dark theme everywhere. **On Windows and on a Mac you will see small differences from 2.3.1:** the scroll bars, the spacing of some dialogs, the blue of selected text. The title bar, the Mac's menu bar, the file dialogs and the order of OK and Cancel stay your platform's own.
- **One typeface on all three.** The interface was drawn in whatever each computer had: Segoe UI on Windows, Helvetica Neue on a Mac. GuildModel now carries its own, **Noto Sans**, with DejaVu Sans for symbols such as ▸ and ⚠, so every label and number is the same shape and width everywhere, and a number does not shift as its digits change. **On Windows and on a Mac the lettering will look different from 2.3.1.** If it does not read well on your screen, *Preferences ▸ Appearance ▸ Typeface ▸ This computer's own* puts your system's fonts back, and please tell us: we would like to know how it looks on your display.
- **The same text size on all three.** GuildModel drew its text a third larger on a Mac than designed, and a little smaller on Windows. **On a Mac, 2.3.2 looks smaller than 2.3.1; on Windows, slightly larger.** If your desktop is set to larger text, GuildModel still follows it, and *Preferences ▸ Appearance ▸ UI scale* sets any size you like: 125% is close to the Mac's old one.
- **The mouse wheel scrolls; it does not change a value it passes over.** Scrolling the Cut or the Machine tab used to change whichever feed, depth or list the pointer crossed. Now the wheel scrolls the panel, in every tab, panel and dialog.
  - **To turn a value with the wheel,** click its number field or its slider. A number field takes a blue outline, a slider a blue line under it, and the wheel turns that one value for as long as the pointer stays on it.
  - **Typing, clicking anywhere else, moving the pointer off the field or scrolling the panel** gives the wheel back to the panel. A value you type and enter is safe from the wheel until you click the field again.
  - **A delay, if you want one.** *Preferences ▸ General ▸ Mouse wheel ▸ Field select delay* puts a wait of up to three seconds between the click and the wheel, so that a click made by mistake, followed at once by a scroll, changes nothing; the blue line grows along the field while it waits. It ships off.
  - **A drop-down list is never changed by the wheel.** Open it and pick.
  - The simulation's scrub bar and the turntable's speed follow the wheel directly, as before.

**A newer version, told without connecting**

- **GuildModel asks no server what the newest version is.** It knows the date of its own release.
- ***Help ▸ Check for a Newer Version…*** opens guild.vision/software in your own browser.
- **A copy more than 45 days old says so,** in one line at the foot of the window: *Open guild.vision/software*, *Later* or *Don't remind me*. It tells you the copy's age, not that a newer one exists. *Preferences ▸ General ▸ Prompts* turns it off or on.

**The blueprint**

- **The views are centered and use the room the page has.** Sheet 1 centers the top and front views on the page and the side view on its own, with the room left over shared evenly. With the hinge detail and the notes off, **legal paper holds the three views at 1:1**, in portrait. A new **1:1.25** scale sits between 1:1 and 1:1.5, so a frame that just misses does not fall a whole step.
- **The view titles are larger, flush left and renamed:** **TOP**, **FRONT** and **SIDE (left temple)**.
- **Sheet 2 carries the frame before forming:** a light dotted outline of the front flat and the temples straight, opened by the splay that forming takes back. Lay a flat frame against it at temple marriage; the caption gives the angle. *Sheet 2: the frame before forming, dotted* turns it off. The DXF carries it on its own layer, `PREFORM`.
- **The lettering has its own colors.** Swatches for the text, the labels and the warnings join the lines and the paper; the presets set all five.
- **A transparent paper.** *Transparent* paints no background, for colored paper or a printer with white toner.
- **The pantoscopic angle.** The control and the notes that said *angle of side* say **pantoscopic angle** now. Saved projects are unchanged.

## Known issues

- **The Windows and Mac changes were made and tested on Linux.** GuildModel now draws the same controls on all three, so what is right on Linux should be right on yours; if a number field crowds its arrows, or anything looks out of place, please send a screenshot.
- **STEPCRAFT on UCCNC is new.** Its programs are checked against Autodesk's own post and in our simulation; air-cut your first one. The profile's work area and spindle range are a D.600's; set yours in `stepcraft_uccnc.yaml`. `G43 H…` expects UCCNC's tool table to hold each tool's length. Re-probing Z after a flip is not written for UCCNC yet; re-zero by hand at the flip's pause.
- **GuildSend draws a shifted bed zero in the wrong place.** Its bed view reads the bed zero's corner but not its shift; the program itself is right.
- **The draft view is a rough assembly.** The hinge axis sits on the endpiece's back face a temple's thickness inside its end face, on the library entry's datum; the panel's *Inset* and *Butt gap* move it. The drop itself is drawn straight down; the curl a bent drop takes toward the head is not drawn. The far temple shows in the side view only where it differs from the near one.
- **The hinge detail is a reference, not the hinge.** It is drawn from the drawn pockets, the barrel count and the screw; a hinge whose plates differ from its pockets, or whose barrel stands off the corner, is not what it shows.
- **The blueprint's DXF carries its dimensions as lines and text,** not as dimension entities; a CAD reads them as drawn.
- **A letter or A4 sheet holds the views below 1:1;** legal holds 1:1 with the hinge detail and the notes off, and A3 or tabloid gives 1:1, the bench's scale.
- **GuildSend reads the front's flip only.** Its guided sequence and its setup sheet describe a temple's flip as the front's, about a machine X line, and its two-file sequence does not know the temple's names: run `temple_anterior_cut.nc` first, then `temple_cut.nc`, and turn the blank over its length. The one file, pausing for the flip, runs in GuildSend as it is.
- **GuildSend infers Z0 from the program zero's words.** A program zero with a Z shift is not read by GuildSend's bed inference; touch off Z by hand after a shift, or leave *Shift Z* at 0 for a job GuildSend sets up.
- **The simulation can list a pocket's wall as uncut.** It places each tool position at its nearest cell, so where a tool's edge lies exactly on a pocket's wall, a column of cells along that wall may be listed under its zone as uncut. The verdict itself sets cells beside a step aside.
- **An emboss on a temple is modeled only.** A mesh that stands above the blank's face needs a blank thicker than the part, which is a later release.
- **The pre-formed blank's nest was shaped for a carved back.** Work on pressed blanks is paused.
- **The fourth axis has not met the bench.** Measure the spindle nose to the table, and the rotary's centerline and sign, before an indexed flip.
- **An edge feature can fold at a very sharp corner.** This is still true from 1.5. After a rebuild, read the log, not the readiness dot. To clear it, move the run's **Trim start** or **Trim end** past the corner.
- **A formed STL is a little lighter than the flat part.** Forming compresses the concave side a few percent. This is expected.

## Downloads: which file do I want?

| File | For |
|---|---|
| `GuildModel-2.3.2-setup.exe` | **Windows, recommended.** Per-user installer (no admin), Start Menu shortcut, `.gmodel` association; upgrades in place. |
| `GuildModel-2.3.2-win64.zip` | Windows portable folder. Unzip and run. |
| `GuildModel-2.3.2-macos-arm64.dmg` / `.zip` | **Mac (Apple Silicon, M1 and later).** Drag to Applications. |
| `GuildModel-2.3.2-macos-x86_64.dmg` / `.zip` | Mac (Intel). |

The Mac builds need **macOS 13 Ventura or later** (the Qt they are built on sets that floor); Windows builds need Windows 10 or later, 64-bit.

**First launch** (the builds are not signed): on Windows, SmartScreen asks once; click *More info ▸ Run anyway*. On macOS, **right-click the app ▸ Open ▸ Open** once.

Pair it with [GuildDraw 2.3.1](https://github.com/csobod/GuildDraw/releases/tag/v2.3.1), which follows the same rule for the mouse wheel, has the same setting for its delay, and looks the same on all three platforms too.

## Learning GuildModel

The [user guide](https://github.com/csobod/GuildModel/blob/main/docs/USER-GUIDE.md) covers opening a drawing, tuning each part, two-sided jobs, the Forming view, the draft view and the blueprint, the worktable and its machines, simulation, export and the GuildSend handoff. Video tutorials are on [my YouTube channel](https://www.youtube.com/@spectacle-maker).

Made by the Guild of American Spectacle Makers. GPL-3.0.
