"""Read files from the base revision of a change, so a branch cannot relax the rules that judge it."""

import os
import subprocess
from pathlib import Path

REF_VARIABLE = 'SECURITY_PROFILES_REF'
REMOTE_PREFIX = 'origin/'


class BaseRef:
    """The revision that admin settings and level exclusions are read from.

    SECURITY_PROFILES_REF names it; on pull requests it defaults to origin/GITHUB_BASE_REF. Without either,
    or outside a git clone, there is no base revision and only the checked-out files apply.
    """

    def __init__(self, root, environ=None):
        """Store the repository root and resolve the name of the base revision from the environment."""
        environ = os.environ if environ is None else environ
        self.root = Path(root)
        name = environ.get(REF_VARIABLE, '')
        if not name or name.endswith('/'):
            branch = environ.get('GITHUB_BASE_REF', '')
            name = REMOTE_PREFIX + branch if branch else ''
        self.name = name if (self.root / '.git').exists() else ''

    def git(self, *arguments):
        """Run git in the repository and return the finished process."""
        return subprocess.run(['git', '-C', str(self.root), *arguments], capture_output=True, text=True,
                              encoding='utf-8', check=False)

    def require_revision(self):
        """Fetch the base branch when the clone lacks it, and raise when the revision stays unavailable."""
        verify = ('rev-parse', '--verify', '--quiet', f'{self.name}^{{commit}}')
        if self.git(*verify).returncode == 0:
            return
        if self.name.startswith(REMOTE_PREFIX):
            branch = self.name[len(REMOTE_PREFIX):]
            self.git('fetch', '--no-tags', '--depth=1', 'origin', f'+refs/heads/{branch}:refs/remotes/origin/{branch}')
        if self.git(*verify).returncode != 0:
            raise RuntimeError(f'base revision {self.name} is not available; check out with fetch-depth: 0')

    def chart_names(self):
        """Return the chart directory names of the base revision, or an empty list without a base revision."""
        if not self.name:
            return []
        self.require_revision()
        listed = self.git('ls-tree', '-d', '--name-only', self.name, '--', 'charts/')
        if listed.returncode != 0:
            raise RuntimeError(f'cannot list charts in {self.name}: {listed.stderr.strip()}')
        return [line.split('/', 1)[1] for line in listed.stdout.splitlines()]

    def read(self, path):
        """Return the text of a file in the base revision, or None when there is no such file or no base revision.

        Raises:
            RuntimeError: When the revision or a file that it contains cannot be read.
        """
        if not self.name:
            return None
        self.require_revision()
        listed = self.git('ls-tree', '--name-only', self.name, '--', path)
        if listed.returncode != 0:
            raise RuntimeError(f'cannot list {path} in {self.name}: {listed.stderr.strip()}')
        if not listed.stdout.strip():
            return None
        shown = self.git('show', f'{self.name}:{path}')
        if shown.returncode != 0:
            raise RuntimeError(f'cannot read {path} in {self.name}: {shown.stderr.strip()}')
        return shown.stdout
