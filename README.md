# Sadeem Video (فيديو سديم)

Fast, native **GTK4 + Libadwaita** cinema video player built directly on **`libmpv`** (`ctypes` + `Gtk.GLArea`), designed for **Sadeem OS** and compatible with **Fedora Silverblue (GNOME)**, **Fedora Kinoite (KDE)**, and standard Fedora Workstation systems.

## Features

- Hardware-accelerated video rendering via `libmpv.so.2` inside `Gtk.GLArea`
- Floating cinema HUD controls, playback speed/audio/subtitle popovers, and native `vsfilter` BiDi compatibility
- Smart playlist sidebar, drag-and-drop, URL opening, and recent history state
- Asynchronous `ffmpeg` seek-bar frame thumbnail previews
- MPRIS2 D-Bus integration (`org.mpris.MediaPlayer2.sadeem_video`)
- 10 built-in UI languages (Arabic, English, French, Spanish, German, Turkish, Indonesian, Portuguese, Russian, Japanese) with isolated RTL/LTR layout handling
- No GNOME-only `gsettings` runtime dependency — runs natively on both GNOME (Silverblue) and KDE Plasma (Kinoite)

## Installation on Fedora

### Using `dnf` (Workstation / standard Fedora)

Download the latest `.rpm` from [GitHub Releases](https://github.com/saifdiv432/sadeem-video/releases):

```bash
sudo dnf install https://github.com/saifdiv432/sadeem-video/releases/latest/download/sadeem-video-latest.noarch.rpm
```

Or install a pinned release version:

```bash
sudo dnf install https://github.com/saifdiv432/sadeem-video/releases/download/v1.0.0/sadeem-video-1.0.0-1.noarch.rpm
```

> **Note:** For H.264/HEVC/AAC patent-encumbered codecs, make sure RPM Fusion Free/Nonfree and `libavcodec-freeworld` are enabled on your Fedora system.

### Using BlueBuild (`recipes/recipe.yml`) for Fedora Silverblue / Kinoite

Add `sadeem-video` to an `rpm-ostree` module in your BlueBuild `recipe.yml` (both Silverblue GNOME and Kinoite KDE images):

```yaml
modules:
  - type: rpm-ostree
    install:
      - mpv-libs
      - https://github.com/saifdiv432/sadeem-video/releases/download/v1.0.0/sadeem-video-1.0.0-1.noarch.rpm
```

## Running Tests Locally

```bash
python3 -B -m unittest discover -s tests -v
```

## Building the RPM Locally

```bash
mkdir -p ~/rpmbuild/{BUILD,RPMS,SOURCES,SPECS,SRPMS}
git archive --format=tar.gz --prefix=sadeem-video-1.0.0/ HEAD -o ~/rpmbuild/SOURCES/sadeem-video-1.0.0.tar.gz
rpmbuild -bb sadeem-video.spec
```

## License

GNU General Public License v3.0 or later — see [LICENSE](LICENSE).
