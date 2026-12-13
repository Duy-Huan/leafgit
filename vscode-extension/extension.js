'use strict';
// LeafGit for VS Code. Talks only to a running LeafGit server over its HTTP API.
// Nothing here reaches Overleaf or GitHub directly, discards work, deletes files or
// forces a push; the server's own safety rules apply to every call.

const vscode = require('vscode');
const fs = require('fs');
const os = require('os');
const path = require('path');
const lib = require('./lib.js');

const TOKEN_KEY = 'leafgit.token';
let secrets;
let output;
const views = {};
let browseRef = 'HEAD';

function server() {
  return lib.normalizeServer(vscode.workspace.getConfiguration('leafgit').get('serverUrl'));
}

async function request(method, route, params, body) {
  const token = await secrets.get(TOKEN_KEY);
  const res = await fetch(lib.buildUrl(server(), route, params), {
    method,
    headers: lib.headers(token, body !== undefined),
    body: body === undefined ? undefined : JSON.stringify(body),
  }).catch(err => {
    throw new Error(`Cannot reach the LeafGit server at ${server()} (run "lgit up"): ${err.message}`);
  });
  if (res.status === 401) throw new Error('The LeafGit server wants a token: run "LeafGit: Set server token".');
  if (!res.ok) {
    let detail = res.statusText;
    try { detail = (await res.json()).detail || detail; } catch (_) { /* not JSON */ }
    throw new Error(typeof detail === 'string' ? detail : JSON.stringify(detail));
  }
  return res;
}

const json = async (...args) => (await request(...args)).json();

async function guarded(action) {
  try {
    return await action();
  } catch (err) {
    output.appendLine(String(err.message || err));
    vscode.window.showErrorMessage(`LeafGit: ${err.message || err}`);
    return undefined;
  }
}

/** Read-only text at a ref (`leafgit-ref:`) and GitHub pages (`leafgit-gh:`). */
class RefContent {
  async provideTextDocumentContent(uri) {
    const { ref, path: file } = lib.parseRefUri(uri.path, uri.query);
    try {
      return (await json('GET', '/api/scm/file', { path: file, ref })).content;
    } catch (_) {
      return ''; // the file is not there on this side of a diff
    }
  }
}

class GhContent {
  async provideTextDocumentContent(uri) {
    const { kind, number } = lib.parseGhUri(uri.path);
    const item = await json('GET', `/api/github/${kind}/${number}`);
    return lib.issueMarkdown(kind, item);
  }
}

const refUri = (ref, file) => {
  const parts = lib.refUriParts(ref, file);
  return vscode.Uri.from(parts);
};

/** One tree view fed by an async loader returning nodes: {label, description?, children?, command?}. */
class Tree {
  constructor(load) {
    this.load = load;
    this.emitter = new vscode.EventEmitter();
    this.onDidChangeTreeData = this.emitter.event;
  }
  refresh() { this.emitter.fire(); }
  getTreeItem(node) {
    const item = new vscode.TreeItem(
      node.label,
      node.children ? vscode.TreeItemCollapsibleState.Collapsed : vscode.TreeItemCollapsibleState.None,
    );
    item.description = node.description;
    item.tooltip = node.tooltip;
    item.command = node.command;
    item.contextValue = node.contextValue;
    if (node.icon) item.iconPath = new vscode.ThemeIcon(node.icon);
    return item;
  }
  async getChildren(node) {
    if (node) return typeof node.children === 'function' ? node.children() : node.children;
    try {
      return await this.load();
    } catch (err) {
      return [{ label: String(err.message || err), icon: 'warning' }];
    }
  }
}

function fileNodes(items) {
  return items.map(n => n.children
    ? { label: n.name, icon: 'folder', children: fileNodes(n.children) }
    : {
      label: n.name, icon: 'file',
      command: { command: 'leafgit.openFile', title: 'Open', arguments: [n.path] },
    });
}

const loaders = {
  async files() {
    const data = await json('GET', '/api/scm/files', { ref: browseRef === lib.WORKTREE ? 'HEAD' : browseRef });
    const label = browseRef === lib.WORKTREE ? 'working tree' : browseRef;
    return [{ label: `Showing: ${label}`, icon: 'git-branch', command: { command: 'leafgit.pickRef', title: 'Pick' } },
      ...fileNodes(lib.buildTree(data.files))];
  },
  async changes() {
    const { changes } = await json('GET', '/api/scm/changes');
    if (!changes.length) return [{ label: 'No changes', icon: 'check' }];
    return changes.map(c => ({
      label: c.path, description: lib.changeLabel(c), icon: 'diff',
      command: { command: 'leafgit.openChange', title: 'Diff', arguments: [c] },
    }));
  },
  async history() {
    const { commits } = await json('GET', '/api/scm/history', { ref: browseRef === lib.WORKTREE ? 'HEAD' : browseRef });
    return commits.map(c => ({
      label: c.message, description: `${c.short} · ${c.author} · ${c.date}`, icon: 'git-commit',
      command: { command: 'leafgit.showCommit', title: 'Show', arguments: [c] },
    }));
  },
  async branches() {
    const info = await json('GET', '/api/scm/branches');
    const mark = name => ({
      label: name, icon: name === info.current ? 'check' : 'git-branch',
      description: name === info.current ? 'current' : undefined,
      command: { command: 'leafgit.switchBranch', title: 'Switch', arguments: [name] },
    });
    return [...info.local.map(mark), ...info.remote.map(name => ({
      label: name, icon: 'cloud',
      command: { command: 'leafgit.pickRef', title: 'Browse', arguments: [name] },
    }))];
  },
  async github() {
    const repo = await json('GET', '/api/github/repo');
    const list = (kind, items) => items.map(i => ({
      label: `#${i.number} ${i.title}`, description: i.state, icon: kind === 'issues' ? 'issues' : 'git-pull-request',
      contextValue: 'ghItem',
      command: { command: 'leafgit.openGitHub', title: 'Open', arguments: [kind, i.number] },
    }));
    return [
      {
        label: repo.slug, icon: 'github', description: repo.isPrivate ? 'private' : 'public',
        tooltip: repo.description || '',
      },
      { label: 'Issues', icon: 'issues', children: async () => list('issues', (await json('GET', '/api/github/issues')).issues) },
      { label: 'Pull requests', icon: 'git-pull-request', children: async () => list('pulls', (await json('GET', '/api/github/pulls')).pulls) },
    ];
  },
};

const refreshAll = () => Object.values(views).forEach(v => v.refresh());

async function modal(message, action) {
  return (await vscode.window.showWarningMessage(message, { modal: true }, action)) === action;
}

const commands = {
  refresh: refreshAll,
  async setToken() {
    const value = await vscode.window.showInputBox({ prompt: 'LeafGit server token', password: true, ignoreFocusOut: true });
    if (value) { await secrets.store(TOKEN_KEY, value); refreshAll(); }
  },
  async clearToken() { await secrets.delete(TOKEN_KEY); refreshAll(); },
  async pickRef(ref) {
    if (typeof ref !== 'string') {
      const info = await json('GET', '/api/scm/branches');
      const names = [...info.local, ...info.remote];
      const picked = await vscode.window.showQuickPick([lib.WORKTREE, ...names, '(type a commit...)'], { placeHolder: 'Show files at' });
      if (!picked) return;
      ref = picked === '(type a commit...)' ? await vscode.window.showInputBox({ prompt: 'Branch, tag or commit' }) : picked;
      if (!ref) return;
    }
    browseRef = ref;
    refreshAll();
  },
  async openFile(file) {
    const doc = await vscode.workspace.openTextDocument(refUri(browseRef === lib.WORKTREE ? lib.WORKTREE : browseRef, file));
    await vscode.window.showTextDocument(doc, { preview: true });
  },
  async openChange(change) {
    const sides = lib.diffSides(change);
    const empty = refUri('HEAD', '.leafgit-empty'); // missing on the server: reads as ''
    const left = sides.left ? refUri(sides.left, change.path) : empty;
    const right = sides.right ? refUri(sides.right, change.path) : empty;
    await vscode.commands.executeCommand('vscode.diff', left, right, `${change.path} (${sides.left || 'none'} ↔ ${sides.right || 'none'})`);
  },
  async showCommit(commit) {
    const detail = await json('GET', '/api/scm/commit', { ref: commit.sha });
    const picked = await vscode.window.showQuickPick(
      detail.files.map(f => ({ label: f.path, description: f.status, file: f })),
      { placeHolder: `${commit.short} ${commit.message}` },
    );
    if (!picked) return;
    const sides = lib.commitDiffSides(detail, picked.file);
    const empty = refUri('HEAD', '.leafgit-empty');
    await vscode.commands.executeCommand(
      'vscode.diff',
      sides.left ? refUri(sides.left.ref, sides.left.path) : empty,
      sides.right ? refUri(sides.right.ref, sides.right.path) : empty,
      `${picked.file.path} @ ${commit.short}`,
    );
  },
  async switchBranch(name) {
    if (!(await modal(`Switch the project to branch "${name}"? Files in the paper folder change.`, 'Switch'))) return;
    await json('POST', '/api/scm/branches/switch', undefined, { name });
    refreshAll();
  },
  async newBranch() {
    const name = await vscode.window.showInputBox({ prompt: 'New branch name (from the current commit)' });
    if (!name) return;
    await json('POST', '/api/scm/branches', undefined, { name });
    refreshAll();
  },
  async commit() {
    const message = await vscode.window.showInputBox({ prompt: 'Commit message for all changes' });
    if (!message) return;
    if (!(await modal('Commit every change in the paper folder?', 'Commit'))) return;
    const res = await json('POST', '/api/git/commit', undefined, { message, push: false });
    vscode.window.showInformationMessage(res.commit ? `Committed ${res.commit}` : 'Nothing to commit');
    refreshAll();
  },
  async syncNow() {
    const plan = await json('POST', '/api/sync/3way', undefined, { dry_run: true, push_github: true });
    output.appendLine(JSON.stringify(plan, null, 2));
    if (!(await modal('Sync with Git and Overleaf now? A dry run was written to the LeafGit output.', 'Sync now'))) return;
    const res = await json('POST', '/api/sync/3way', undefined, { dry_run: false, push_github: true });
    output.appendLine(JSON.stringify(res, null, 2));
    vscode.window.showInformationMessage('LeafGit: sync finished. See the LeafGit output for the report.');
    refreshAll();
  },
  async compile() {
    const res = await json('POST', '/api/compile', undefined, {});
    if (res.success) vscode.window.showInformationMessage('LeafGit: compiled.', 'Open PDF').then(c => c && commands.openPdf());
    else vscode.window.showErrorMessage('LeafGit: compile failed. See the LeafGit output.');
    if (!res.success) output.appendLine(res.log || res.error || JSON.stringify(res));
  },
  async openPdf() {
    const res = await request('GET', '/api/pdf');
    const file = path.join(os.tmpdir(), `leafgit-${Date.now()}.pdf`);
    fs.writeFileSync(file, Buffer.from(await res.arrayBuffer()));
    await vscode.env.openExternal(vscode.Uri.file(file));
  },
  async openGitHub(kind, number) {
    const uri = vscode.Uri.from({ scheme: lib.GH_SCHEME, path: lib.ghUriPath(kind, number) });
    await vscode.commands.executeCommand('markdown.showPreview', uri).then(undefined, async () => {
      await vscode.window.showTextDocument(await vscode.workspace.openTextDocument(uri));
    });
  },
  async newIssue() {
    const title = await vscode.window.showInputBox({ prompt: 'Issue title' });
    if (!title) return;
    const body = (await vscode.window.showInputBox({ prompt: 'Description (optional)' })) || '';
    if (!(await modal(`Publish issue "${title}" on GitHub?`, 'Create issue'))) return;
    const res = await json('POST', '/api/github/issues', undefined, { title, body });
    vscode.window.showInformationMessage(`Created ${res.url}`);
    refreshAll();
  },
  async newPull() {
    const info = await json('GET', '/api/scm/branches');
    const head = await vscode.window.showQuickPick(info.local, { placeHolder: 'Branch with the changes (head)' });
    if (!head) return;
    const base = await vscode.window.showQuickPick(info.local.filter(b => b !== head), { placeHolder: 'Merge into (base)' });
    if (!base) return;
    const title = await vscode.window.showInputBox({ prompt: 'Pull request title' });
    if (!title) return;
    if (!(await modal(`Publish pull request ${head} → ${base} on GitHub? The branch must already be pushed.`, 'Create pull request'))) return;
    const res = await json('POST', '/api/github/pulls', undefined, { title, body: '', head, base });
    vscode.window.showInformationMessage(`Created ${res.url}`);
    refreshAll();
  },
};

function syncDirtyBuffers() {
  const dirty = vscode.workspace.textDocuments
    .filter(doc => doc.isDirty && doc.uri.scheme === 'file')
    .map(doc => vscode.workspace.asRelativePath(doc.uri, false));
  request('POST', '/api/ide/dirty-files', undefined, { files: dirty }).catch(() => {});
}

function activate(context) {
  secrets = context.secrets;
  output = vscode.window.createOutputChannel('LeafGit');
  context.subscriptions.push(
    output,
    vscode.workspace.onDidChangeTextDocument(() => syncDirtyBuffers()),
    vscode.workspace.onDidSaveTextDocument(() => syncDirtyBuffers()),
    vscode.workspace.onDidCloseTextDocument(() => syncDirtyBuffers()),
    vscode.workspace.registerTextDocumentContentProvider(lib.REF_SCHEME, new RefContent()),
    vscode.workspace.registerTextDocumentContentProvider(lib.GH_SCHEME, new GhContent()),
    vscode.window.registerUriHandler({
      async handleUri(uri) {
        await guarded(async () => {
          const target = lib.parseOpenLink(uri.query);
          if (target && target !== server()
            && await modal(`Use the LeafGit server ${target}? Only accept an address you recognise.`, 'Use this server')) {
            await vscode.workspace.getConfiguration('leafgit').update('serverUrl', target, vscode.ConfigurationTarget.Global);
          }
          await vscode.commands.executeCommand('workbench.view.extension.leafgit');
          refreshAll();
        });
      },
    }),
    vscode.workspace.onDidChangeConfiguration(e => e.affectsConfiguration('leafgit') && refreshAll()),
  );
  for (const name of Object.keys(loaders)) {
    views[name] = new Tree(loaders[name]);
    context.subscriptions.push(vscode.window.registerTreeDataProvider(`leafgit.${name}`, views[name]));
  }
  for (const [name, run] of Object.entries(commands)) {
    context.subscriptions.push(vscode.commands.registerCommand(`leafgit.${name}`, (...args) => guarded(() => run(...args))));
  }
}

module.exports = { activate, deactivate() {} };
