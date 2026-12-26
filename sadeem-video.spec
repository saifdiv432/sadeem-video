Name:           sadeem-video
Version:        %{?pkg_version}%{!?pkg_version:1.0.5}
Release:        1
Summary:        Sadeem Video — GTK4 + Libadwaita Cinema Video Player powered by libmpv
License:        GPL-3.0-or-later
URL:            https://github.com/saifdiv432/sadeem-video
Source0:        %{name}-%{version}.tar.gz
BuildArch:      noarch

Requires:       python3
Requires:       python3-gobject
Requires:       gtk4
Requires:       libadwaita
Requires:       mpv-libs
Requires:       hicolor-icon-theme
Recommends:     (ffmpeg or ffmpeg-free)
Recommends:     amiri-fonts
Recommends:     vazirmatn-fonts

%description
Sadeem Video (فيديو سديم) is a fast, native GTK4 and Libadwaita video player
built directly on libmpv via ctypes and Gtk.GLArea, featuring hardware-accelerated
playback, MPRIS D-Bus controls, RTL/LTR subtitle and UI support, playlists,
seek-bar thumbnail previews, and clean integration across both Fedora Silverblue
(GNOME) and Fedora Kinoite (KDE).

%prep
%setup -q

%build
# Pure Python + GTK4/Libadwaita UI files; no native compilation required.

%install
install -D -m 0755 usr/bin/sadeem-video %{buildroot}%{_bindir}/sadeem-video
install -D -m 0644 usr/share/applications/sadeem-video.desktop %{buildroot}%{_datadir}/applications/sadeem-video.desktop
install -D -m 0644 usr/share/icons/hicolor/scalable/apps/sadeem-video.svg %{buildroot}%{_datadir}/icons/hicolor/scalable/apps/sadeem-video.svg
ln -sfn sadeem-video.svg %{buildroot}%{_datadir}/icons/hicolor/scalable/apps/org.sadeem.Video.svg
install -d -m 0755 %{buildroot}%{_datadir}/sadeem-video
install -m 0644 usr/share/sadeem-video/*.py %{buildroot}%{_datadir}/sadeem-video/

%files
%license LICENSE
%doc README.md
%attr(0755,root,root) %{_bindir}/sadeem-video
%{_datadir}/applications/sadeem-video.desktop
%{_datadir}/icons/hicolor/scalable/apps/sadeem-video.svg
%{_datadir}/icons/hicolor/scalable/apps/org.sadeem.Video.svg
%{_datadir}/sadeem-video/

%changelog
* Thu Dec 03 2026 Sadeem OS <saifdiv432@users.noreply.github.com> - 1.0.2-1
- Wave 4 fixes: remove preexec_fn for posix_spawn, subtitle open guard, seek guard & clamping, atomic StateStore, mpv handle cleanup on init error, and restart from 0.0 at EOF

* Sun Nov 29 2026 Sadeem OS <saifdiv432@users.noreply.github.com> - 1.0.0-1
- Initial standalone RPM release (v1.0.0) split from Sadeem OS
