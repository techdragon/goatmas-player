# Self-contained VCS package: makepkg fetches the repository itself, so this
# file works from a clone, on its own, or in a clean chroot build.
#
#   git clone https://github.com/techdragon/goatmas-player.git
#   cd goatmas-player && makepkg -si
#
# It builds what is pushed to the default branch, not uncommitted local edits.

_pkgname=goatmas-player
pkgname=$_pkgname-git
pkgver=0.1.0.r1.g0000000
pkgrel=1
pkgdesc="Single-purpose YouTube livestream player that stays live (Qt + libmpv)"
arch=('any')
url="https://github.com/techdragon/goatmas-player"
# No LICENSE file in the repository yet; change this when one is added.
license=('unknown')
# Either Qt binding works at runtime (PyQt6 is tried first, then PyQt5).
# pacman cannot express "one of these two", so PyQt6 is the hard dependency:
# it is the binding the app prefers and what Plasma 6 already has Qt for; on
# Plasma 5 it only pulls in qt6-base alongside Qt 5. To run on PyQt5 only,
# swap the two entries (or install python-pyqt5 and set GOATMAS_QT=5).
#
# Version floors are the oldest releases this was actually run against, not
# proven minimums. yt-dlp is deliberately unversioned here: a newer per-user
# copy also satisfies the app, so prepare() checks the copy that will be used.
depends=('python' 'mpv>=0.37' 'yt-dlp' 'python-mpv>=1.0' 'python-pyqt6')
_ytdlp_min=2026.10.26
makedepends=('git' 'python-build' 'python-installer' 'python-setuptools' 'python-wheel')
optdepends=('python-pyqt5: alternative Qt binding (used when PyQt6 is missing or GOATMAS_QT=5)')
provides=("$_pkgname")
conflicts=("$_pkgname")
source=("$_pkgname::git+$url.git")
sha256sums=('SKIP')

pkgver() {
  cd "$srcdir/$_pkgname"
  local base
  base=$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' goatmas_player/__init__.py)
  printf '%s.r%s.g%s' "$base" "$(git rev-list --count HEAD)" "$(git rev-parse --short=7 HEAD)"
}

prepare() {
  # YouTube breaks old yt-dlp releases, so fail here with a fix rather than at
  # first launch. Same lookup as the app: ~/.local/bin first, then PATH.
  local ytdlp="$HOME/.local/bin/yt-dlp" have
  [[ -x $ytdlp ]] || ytdlp=$(command -v yt-dlp)
  have=$("$ytdlp" --version)
  if (( $(vercmp "$have" "$_ytdlp_min") < 0 )); then
    error "yt-dlp %s (%s) is older than %s, the oldest release tested against YouTube." \
      "$have" "$ytdlp" "$_ytdlp_min"
    plain "Install a current copy for your user, then run makepkg again:"
    plain "  python -m pip install --user --break-system-packages -U yt-dlp"
    return 1
  fi
  msg2 "yt-dlp %s (%s)" "$have" "$ytdlp"
}

build() {
  cd "$srcdir/$_pkgname"
  python -m build --wheel --no-isolation
}

check() {
  cd "$srcdir/$_pkgname"
  # Controller logic only; needs neither Qt nor mpv.
  python -m unittest discover -s tests
}

package() {
  cd "$srcdir/$_pkgname"
  python -m installer --destdir="$pkgdir" dist/*.whl
  install -Dm644 packaging/goatmas-player.desktop \
    "$pkgdir/usr/share/applications/goatmas-player.desktop"
  install -Dm644 README.md "$pkgdir/usr/share/doc/$_pkgname/README.md"
}
