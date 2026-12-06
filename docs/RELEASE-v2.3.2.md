**GuildModel 2.3.2** shows the frame married, lays the blueprint out properly, keeps the window answering while an embossed mesh or a large part is rebuilt, and makes the interface read and behave the same on Windows, macOS and Linux. **Marriage** on the Draft panel trims each endpiece to its temple, as the bench does after assembly, in the 3D model and on the blueprint. A tool you add to the library can be given the name the tool lists show. The three views are centered and spaced on the page, legal paper holds them at 1:1, and sheet 2 shows the frame before forming for temple marriage. Number fields are no longer crowded by their arrows on Windows or on a Mac, the arrows are the same clear chevrons GuildDraw draws, all three platforms now share one style, one palette, one text size and one typeface, the mouse wheel scrolls a panel without changing whatever value it passes over, and GuildModel can tell you when your copy is old without asking a server.

Thank you to everyone filing issues and keeping the conversation going. For continued support and conversation, please visit our [RootApp Server](https://guild.vision/community) and follow me on [my YouTube channel](https://www.youtube.com/@spectacle-maker).

## New in 2.3.2

**Marriage**

- **The draft view and the blueprint can show the frame married.** Marriage is the hand step after forming and assembly: with the temple hung, the endpiece is filed until its outer end, its top and its bottom run into the temple's without a step. *Marriage ▸ Trim the endpieces to the temples*, on the Draft panel (*View ▸ Draft*, D), shows the frame finished that way: in the assembled 3D model, in the blueprint's three views and in the dimensions that read them.
- **No program cuts it.** The cut follows the temple's length through the endpiece. After forming, that is not the direction the front was cut in, so it cannot be made from the posterior on the flat blank. The parts are cut as drawn; Marriage is the drawing of what the bench then does.
- **Decided at the joint, edge by edge.** Each temple's outer face and its top and bottom edges are carried forward through the endpiece. Where the endpiece stands proud of one of them at the joint by no more than **Trim up to** (3 mm as shipped), that edge is brought flush. Where it stands prouder, the step is taken as the design's, such as a brow line carried past a lower temple, and that edge is left as drawn; raise the limit to marry it.
- **Faired, not notched.** The trimmed edge is flush along the endpiece and runs back into the drawn outline where the outline leaves the temple's line. The rim's outer edge under the endpiece keeps its place.
- **The readout says what it takes,** per side and per edge: `R: outer 1.7, top left, 3.4 proud, bottom 0.6 mm`. *temple proud* marks a step that only filing the temple will close.
- **On the blueprint,** the notes carry a *Marriage* line with the same figures, the total front width is the married front's, and the title block reads *Assembly drawing, after forming and marriage*. Sheet 2's dotted frame before forming is unchanged.
- **A cat-eye's horns keep their corners.** Where the top or the bottom is left as the design's, the end is filed over the temple's height only, and the trim fades out beyond that edge.
- **A trim that would reach a lens is left as drawn.** A top or bottom trim that would move a lens aperture, or leave less than 1 mm of rim between the aperture and the filed edge, is left; the readout says `top left, reaches the lens`.
- **Off until you turn it on,** and saved with the project. An existing project draws as it did.

**The tool library**

- **A tool you add can be named where it counts.** Every tool list on the Cut tab shows a tool's **Id**. *Preferences ▸ Tools* let you edit a tool's *Name* only, so a tool added there stayed `new_tool` in every list. The Id is now a field: a new tool takes its Id from its Name as you type it (*Long 2 mm flat* becomes `long_2_mm_flat`), or you type one.
- **A tool already in your library can be renamed too.** Select it in *Preferences ▸ Tools* and type a new Id. Shipped tools keep theirs, and an Id in use is refused.
- **Nothing loses its tool.** The open project follows a rename at once, on every part, and so do your stored part defaults. A project saved under the old Id reads as the tool's present one when you open it.
- **Enter in the Id field commits the Id** and leaves Preferences open. It used to close the dialog as OK does, before the note that says why an Id was refused could be read.

**Embossing**

- **Moving an embossed mesh no longer freezes the window.** The first time a mesh was touched in a session (*Move on the part*, a change of face, *Re-snap*), GuildModel searched it for its flat back in a way that took from half a minute to several minutes on a scanned ornament, and the window stood still meanwhile; it looked like a crash. The search now takes under a second and finds the same face. This was in 2.3.0 and 2.3.1 on every platform.
- **A mesh is read once.** Each change to an embossed mesh rebuilt the model and read the mesh again from its file. It is now read once for a session, so a change costs the cut alone.
- **A change to a mesh rebuilds the mesh's part of the model only.** The frame under it is kept between builds, and the checks that follow a build (the mesh check, the undercut report, a deboss's contact) run with the build and no longer on the window. On our largest ornament, 381,000 triangles, one change held the window for 2.3 seconds; it now holds it for a third of a second, and for an eighth with the mesh simplified.
- **A dense mesh is simplified at the size you place it at.** The offer used to be 0.02 mm in the file's own units, for meshes over 250,000 triangles; an ornament placed at a twentieth of its size kept nearly every triangle. It is now **0.01 mm at the placed size**, offered for any mesh over 50,000 triangles that it at least halves, and the question states both counts. The tolerance follows **Size**, and **the file is kept whole in the project**: enlarge the mesh later and it is made again from the file's full detail.
- **Importing a mesh no longer holds the window.** A large file is read, mended and seated under a progress dialog with a Cancel button. A file dropped from the file manager no longer holds the file manager either.
- **A mesh with no flat face is seated on the side of its box.** A free-form piece has no flat back, and GuildModel used to seat it on whatever small flat patch it found, sometimes tilted and through the middle of the piece. It now sits on the side of its bounding box across its thinnest axis, and the log says so. **Flip** turns it over.
- ***Move on the part* stays on** after each drag, until you untick it or change part.
- **A dragged mesh stays on its face.** A drag used to choose the face from the surface under the cursor. In the usual view of the back, a mesh set to the front went back to the back at the first move; seen from the front at a slant, it jumped onto the walls of the lens openings it crossed. A drag now keeps the mesh on the face **Snap to** names, from either side of the part. To move a mesh to another face, change **Snap to**. A mesh dropped from the file manager still lands on the face under the cursor.
- **A deboss that touches nothing says so.** The log was meant to name the gap and never did.
- **No ghost of the front behind the other parts.** In 2.3.0 and 2.3.1, once a front with an embossed mesh had been shown, every other tab drew a faint front behind its own part. It is gone.

**Rebuilds and the 3D view**

- **The part stays on screen while it is rebuilt,** in the display mode you chose. Every rebuild used to empty the viewer first and put the display mode back to *Shaded*; through a slider drag the viewer was empty most of the time.
- **A cutting setting no longer rebuilds a temple or a block.** Changing a tool, the onion skin, the hand allowance, the holding or the tip bend on a temple's Cut tab rebuilt its model each time: 2.5 seconds on an engraved temple, the window not answering for 1.6 of them. Those settings do not shape the part, and now build nothing.
- **An engraved temple's tab opens at once.** The first visit froze the window for about a second and a half while the model was checked; the check is done with the build.
- **A value stepped up and back down builds nothing,** and neither does a slider let go where it was picked up.
- **A kernel chosen in Preferences rebuilds the model.** The old kernel's model used to stay on screen until something else changed.
- **Generate, Simulate and the worktable share one relief of the front,** and a rebuild after a feature, a pocket, an inlay or a mesh changes reuses the front's base. On our reference project, Simulate after Generate takes 0.9 s instead of 3.1 s, Generate again 1.2 s instead of 3.3 s, and such a rebuild 0.3 s instead of 0.64 s. Every program is the same, byte for byte.
- **A simulation lands sooner.** The finished stock is shaped with the simulation, not after it: a front's simulation held the window for 1.3 seconds as it landed, and now for under half a second. Playback ticks are three times quicker.
- **The worktable's program is posted under the progress dialog,** where the window used to stand still for it.
- **The viewer says *Building…*** beside its own label while a new model is on its way.
- **A Stock handle moves the ghost box while you drag it.** A change of stock no longer redraws the part.
- **The 2D view pans and zooms over a program quickly.** A front's program of 60,000 points took 111 ms a step; it takes 25 ms, and the measuring tool's hover a millisecond.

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
- **A blueprint is made five times faster.** Each view's hidden lines are worked out once, whatever scales are tried: a letter blueprint of the test project takes 3.2 s instead of 16 s. The sheets are the same.

**The worktable, the machines and the temples**

- **The Ultra's work area is its own.** The `guild_cnc` profile carried the Nova's 200 mm of Y travel; it is 300 mm, as measured on the Ultra.
- **The bed program's rapid height clears the nosepad block,** which stands 10 mm over the front's 6 mm sheet on the Guild bed.
- **A bed keeps what GuildModel does not know.** A bed saved by GuildSend's table workshop carries settings GuildModel does not use; they were lost when GuildModel saved the bed, and now ride through.
- **A new drawing's temples open unlinked when GuildDraw holds their blanks apart.** They used to open linked, with two sizes.
- **A temple with no hinge pocket is bent from its tip in the draft view,** as GuildDraw bends it. It used to bend the wrong end.

## Known issues

- **The Windows and Mac changes were made and tested on Linux.** GuildModel now draws the same controls on all three, so what is right on Linux should be right on yours; if a number field crowds its arrows, or anything looks out of place, please send a screenshot.
- **STEPCRAFT on UCCNC is new.** Its programs are checked against Autodesk's own post and in our simulation; air-cut your first one. The profile's work area and spindle range are a D.600's; set yours in `stepcraft_uccnc.yaml`. `G43 H…` expects UCCNC's tool table to hold each tool's length. Re-probing Z after a flip is not written for UCCNC yet; re-zero by hand at the flip's pause.
- **GuildSend draws a shifted bed zero in the wrong place.** Its bed view reads the bed zero's corner but not its shift; the program itself is right.
- **Marriage is drawn, not cut, and it is a rule, not a hand.** It trims the front only; where the temple stands proud, the readout says so and the temple is yours to file. The fairing follows the drawn outline at each depth; an endpiece with a deep relief or an embossing at the joint is drawn more simply than a file would leave it. Compare the 3D view with the frame in your hand.
- **The draft view is a rough assembly.** The hinge axis sits on the endpiece's back face a temple's thickness inside its end face, on the library entry's datum; the panel's *Inset* and *Butt gap* move it. The drop itself is drawn straight down; the curl a bent drop takes toward the head is not drawn. The far temple shows in the side view only where it differs from the near one.
- **The hinge detail is a reference, not the hinge.** It is drawn from the drawn pockets, the barrel count and the screw; a hinge whose plates differ from its pockets, or whose barrel stands off the corner, is not what it shows.
- **The blueprint's DXF carries its dimensions as lines and text,** not as dimension entities; a CAD reads them as drawn.
- **A letter or A4 sheet holds the views below 1:1;** legal holds 1:1 with the hinge detail and the notes off, and A3 or tabloid gives 1:1, the bench's scale.
- **GuildSend reads the front's flip only.** Its guided sequence and its setup sheet describe a temple's flip as the front's, about a machine X line, and its two-file sequence does not know the temple's names: run `temple_anterior_cut.nc` first, then `temple_cut.nc`, and turn the blank over its length. The one file, pausing for the flip, runs in GuildSend as it is.
- **GuildSend infers Z0 from the program zero's words.** A program zero with a Z shift is not read by GuildSend's bed inference; touch off Z by hand after a shift, or leave *Shift Z* at 0 for a job GuildSend sets up.
- **The simulation can list a pocket's wall as uncut.** It places each tool position at its nearest cell, so where a tool's edge lies exactly on a pocket's wall, a column of cells along that wall may be listed under its zone as uncut. The verdict itself sets cells beside a step aside.
- **A simplified mesh is within 0.01 mm of its file at the placed size,** and the model, the program and an exported STL are made from the simplified mesh. Answer *No* to the offer to keep every triangle; builds are then slower. A mesh simplified in an older project keeps its old tolerance until you change its row.
- **A front with an embossed mesh exports an STL whose triangles are in another order than 2.3.1's.** The shape is the same.
- **A tool renamed in 2.3.2 forgets its old Ids if an older GuildModel saves its Preferences.** The record of a rename is new; 2.3.1 and earlier write the library without it when you press OK in their Preferences, and a project saved under the old Id then no longer finds the tool.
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

Pair it with [GuildDraw 2.3.2](https://github.com/csobod/GuildDraw/releases/tag/v2.3.2), which follows the same rule for the mouse wheel, has the same setting for its delay, and looks the same on all three platforms too.

## Learning GuildModel

The [user guide](https://github.com/csobod/GuildModel/blob/main/docs/USER-GUIDE.md) covers opening a drawing, tuning each part, two-sided jobs, the Forming view, the draft view and the blueprint, the worktable and its machines, simulation, export and the GuildSend handoff. Video tutorials are on [my YouTube channel](https://www.youtube.com/@spectacle-maker).

Made by the Guild of American Spectacle Makers. GPL-3.0.
