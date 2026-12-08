# Changelog

Notable changes to this project are recorded here.

## [Unreleased]

## [1.0.1] - 2026-12-09

### Changed

- Route the Fire's Play, Pause, and Stop buttons through Resolume's tempo
  controller OSC state parameter (`0`, `1`, and `2`).
- Read the Pattern/Song LED tempo from Resolume's parameter REST endpoint
  every two seconds, while keeping the pulse local to the bridge.
- Initialize BPM and transport state from the WebSocket composition snapshot.

### Fixed

- Make Stop invoke Resolume's native transport command instead of mapping it
  to a pause-like state and disconnecting all clips.

### Removed

- Remove Ableton Link integration. Tempo pulses use the current BPM from
  Resolume's REST API and are not phase-synchronized with other applications.

## [1.0.0] - 2026-12-08

### Added

- First public release of the Akai Fire and Resolume Arena MIDI/OSC bridge.
- Windows executable, local build script, and GitHub Actions release workflow.
- Clip-grid controls and LED feedback, clip preview colors, encoder mapping,
  transport controls, and Ableton Link beat indication.
