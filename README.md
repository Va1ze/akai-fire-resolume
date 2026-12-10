# Akai Fire for Resolume Arena

A Windows MIDI/OSC bridge that adds clip launching, grid feedback, transport
controls, and modifier-based MIDI mapping for the Akai Fire and Resolume Arena.

> This is an independent community project. Akai, FL Studio, and Resolume are
> trademarks of their respective owners; this project is not affiliated with
> or endorsed by them.

## Get the app

Download the latest `AkaiFire-Resolume.exe` from
[GitHub Releases](https://github.com/Va1ze/akai-fire-resolume/releases/latest).
The executable is a console application: keep its window open while using the
controller and press **Ctrl+C** there to stop it.

You do not need Python to run a released executable. You still need Windows,
the Akai Fire MIDI device, Resolume Arena, and the MIDI/OSC setup below.

See [CHANGELOG.md](CHANGELOG.md) for release history and upcoming changes.

## Features

- Launch Resolume clips and columns from the Fire's 4 x 12 main pad grid.
- Scroll the visible grid through up to 20 layers and 128 columns.
- Show empty slots in dim gray, occupied clips in a color sampled from their
  preview, and active clips with a smooth pulse.
- Receive live composition structure over WebSocket and clip/bypass state over
  OSC; use REST for clip previews and low-frequency BPM updates.
- Toggle composition and visible-layer bypass using the track-control buttons.
- Route the four rotary encoders to MIDI CC 1-4, Shift + encoders to CC 5-8,
  and Alt + encoders to CC 9-12. Encoder touch messages pass through unchanged.
- Map the Step, Note, Drum, and Perform buttons to three modifier banks of MIDI
  notes. Shift and Alt select the additional banks.
- Control Play, Pause, and Stop directly via Resolume OSC.
- Pulse the Pattern/Song LED at Resolume's current BPM while playing,
  with a stronger pulse every fourth beat.

The four pads at the right edge are RGB shortcut pads. Their colors and
brightness follow MIDI feedback from Resolume. The top row of the main grid
alternates turquoise and blue in groups of four columns.

## Requirements

- Windows 10 or later (64-bit).
- Akai Fire connected and visible as a MIDI device.
- Resolume Arena with MIDI input/output and OSC configured.
- For the Python source version or local builds: Python 3.12 and loopMIDI.

## Setup

### 1. Create virtual MIDI ports

Install [loopMIDI](https://www.tobias-erichsen.de/software/loopmidi.html) and
create two ports:

- `AkaiFire_to_Resolume`
- `Resolume_to_AkaiFire`

### 2. Configure Resolume

In Resolume, set MIDI Input to `AkaiFire_to_Resolume` and MIDI Output to
`Resolume_to_AkaiFire`. Keep these ports separate to prevent feedback loops.

Enable OSC Output and use the **Output All OSC Messages** preset, targeting
`127.0.0.1:7001`. Enable OSC Input on `127.0.0.1:7000` (or use the command-line
options below). Enable the Resolume Webserver for the composition WebSocket and
clip preview thumbnails; its default address is `127.0.0.1:8080`. The Pattern/
Song LED reads the tempo parameter through REST every two seconds and pulses
locally; it does not synchronize beat phase with other apps.

### 3. Run the application

Download and run the latest executable from
[GitHub Releases](https://github.com/Va1ze/akai-fire-resolume/releases/latest).
Alternatively, run from source:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python main.py --list-ports
```

Use the port names shown by `--list-ports` to start the bridge:

```powershell
python main.py --fire-in "FL STUDIO FIRE" --fire-out "FL STUDIO FIRE" `
  --virtual-in "Resolume_to_AkaiFire" `
  --virtual-out "AkaiFire_to_Resolume"
```

Keep the terminal or executable window open while the bridge is running. Press
**Ctrl+C** in that window to exit.

## Controls

| Fire control | Action |
| --- | --- |
| Top main-grid row | Launch columns |
| Other three main-grid rows | Launch clips on the visible layers |
| Pattern Up / Down | Scroll the visible layer window |
| Hold both Pattern buttons | Reset the layer window to layers 3, 2, 1 |
| Browser | Cycle clip-pad color algorithm; Browser LED indicates the selected mode |
| Grid Left / Right | Scroll columns with a short animation |
| Four Mute/Solo buttons | Toggle composition or visible-layer bypass |
| Four rotary encoders | Send CC 1-4 |
| Shift + rotary encoders | Send CC 5-8 |
| Alt + rotary encoders | Send CC 9-12 |
| Step / Note / Drum / Perform | Send one of three assignable MIDI-note banks |
| Play / Stop / Rec | Resolume OSC transport: Play, Pause, and Stop |
| Pattern/Song LED | Local tempo pulse; brighter every fourth beat |

When both Shift and Alt are held, the action buttons and encoder controls are
suppressed.

## Build the Windows executable

Install Python 3.12 and run this from PowerShell in the project folder:

```powershell
.\build.ps1
```

The script creates a separate `.venv-build` environment, installs the
application and build dependencies, and writes
`dist\AkaiFire-Resolume.exe`. Build output and virtual environments are ignored
by Git.

GitHub Actions runs the test suite on pushes and pull requests. Pushing a
version tag such as `v1.0.0` builds the Windows executable and attaches it to a
GitHub Release. To build without publishing a release, run the **Build Windows
release** workflow manually; the executable will be available as a workflow
artifact.

## Useful commands

```powershell
python main.py --list-ports
python main.py --monitor-midi
python main.py --monitor-osc
python main.py --monitor-osc --osc-verbose
python main.py --test-button-leds
```

Optional connection overrides:

- `--osc-host` and `--osc-port`: local OSC output listener (defaults:
  `127.0.0.1:7001`).
- `--resolume-osc-host` and `--resolume-osc-port`: Resolume OSC input
  (defaults: `127.0.0.1:7000`).
- `--resolume-rest-host` and `--resolume-rest-port`: Resolume Webserver
  (defaults: `127.0.0.1:8080`).
- `--fire-in`, `--fire-out`, `--virtual-in`, and `--virtual-out`: MIDI port
  name selectors.

## Development

Run the test suite with:

```powershell
python -m unittest discover -s tests -v
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for the branch and pull-request workflow.
The project uses `main` for stable releases and `develop` for integration.

## License

This project is released under the MIT License. See [LICENSE](LICENSE).
