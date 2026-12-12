# Third-party notices

Beamer desktop is distributed under the GNU General Public License, version 3 only. The full text
is in `LICENSE`.

The desktop apps include B612 Mono and Hanken Grotesk font files. Their SIL Open Font License 1.1
texts are in `Licences/B612Mono-OFL.txt` and `Licences/HankenGrotesk-OFL.txt` on macOS, and in the
installer's `licences` folder on Windows. The Chakra Petch SIL Open Font License 1.1 text is also
included for the shared Beamer release notice set; the desktop apps do not currently bundle that
font. See `Licences/ChakraPetch-OFL.txt`. Upstream projects: [B612](https://github.com/polarsys/b612),
[Hanken Grotesk](https://github.com/marcologous/hanken-grotesk), and [Chakra Petch](https://github.com/m4rc1e/Chakra-Petch).

The Windows and Linux desktop apps use PySide6 Essentials and Qt. The Qt for Python Community
Edition is available under LGPLv3/GPLv3 or the Qt commercial licence. The LGPLv3 text is included
as `Licences/LGPL-3.0.txt`. Qt libraries are dynamically linked libraries in these builds. Source and
licensing details are available from <https://doc.qt.io/qtforpython-6/>.

The Windows app is built with PyInstaller. Its GPL licence and bootloader exception are reproduced
in `Licences/PyInstaller-COPYING.txt`; the exception permits linking or embedding the compiled bootloader in
programs under other licences, subject to the terms in that file.

The optional Windows fullscreen viewer bundles selected GStreamer runtime plugins and their
required DLLs. The original licence texts and notices supplied with the GStreamer MSVC runtime are
included in the installer under `licences/GStreamer`.

The resolved package versions and licence metadata for the active platform are printed by
`tools/dependency_licences.py` when run with that platform's installed build environment.

Linux protected group identities use [SecretStorage](https://github.com/mitya57/secretstorage)
(BSD-3-Clause), with [cryptography](https://github.com/pyca/cryptography)
(Apache-2.0 OR BSD-3-Clause) and the existing Jeepney D-Bus transport. Their package distributions
include the upstream licence texts; the Flatpak installs the package metadata with the libraries.

The native Linux source install (Arch `PKGBUILD` and Nix) ships an unmodified copy of
[segno](https://github.com/heuer/segno) 1.6.6 (BSD-3-Clause, pure Python) for the pairing QR code,
because Arch's official repositories do not carry it. The copy is in `packaging/linux/vendor/segno`
and its licence is installed as `share/doc/beamer/Licences/segno-BSD-3-Clause.txt`.
