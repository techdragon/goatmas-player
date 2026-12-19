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
depends=('python' 'mpv' 'yt-dlp' 'python-mpv' 'python-pyqt6')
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
