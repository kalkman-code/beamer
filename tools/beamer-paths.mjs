import fs from 'node:fs';
import {execFileSync} from 'node:child_process';

export function resolveBeamerPaths() {
  const buildsRoot = '/Volumes/Builds';
  let volumeDevice = '';
  let parentDevice = '';
  try {
    volumeDevice = execFileSync('stat', ['-f', '%d', buildsRoot], {encoding: 'utf8'}).trim();
    parentDevice = execFileSync('stat', ['-f', '%d', '/Volumes'], {encoding: 'utf8'}).trim();
  } catch {}
  if (!fs.existsSync(buildsRoot) || !volumeDevice || volumeDevice === parentDevice) {
    throw new Error(`${buildsRoot} is not mounted; refusing to use Lima defaults on the internal disk`);
  }
  process.env.LIMA_HOME ||= `${buildsRoot}/lima`;
  return {limaHome: process.env.LIMA_HOME, worktreeRoot: `${buildsRoot}/beamer`};
}

export function reportBeamerPaths(paths) {
  console.log(`LIMA_HOME=${paths.limaHome}\nBEAMER_WORKTREE_ROOT=${paths.worktreeRoot}`);
}
