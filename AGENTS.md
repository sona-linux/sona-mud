# Rules for AI assistants

Before changing anything in this repository, read the organization-wide Sona Linux rules and skills first:

- Organization rules and skills: https://github.com/sona-linux/.github (AGENTS.md, on-a-sona-computer.md, and skills/)
- Full Sona rules and lessons learned: https://github.com/sona-linux/Sona (AGENTS.md and LESSONS.md)


Core requirements:
- Never break the user's screen reader or sound. Never run pkill or killall, and never start Linda on a real desktop session.
- Run GUI and virtual machine tests in isolated hidden displays (Xvfb) with private XDG_RUNTIME_DIR and HOME, and unset DISPLAY and WAYLAND_DISPLAY for hidden VMs.
- Every user action needs a button or menu item with a unique mnemonic, not only a keyboard shortcut.
- Work on a branch in a separate git worktree, open a pull request to main, and never merge without explicit approval.
- Never commit secrets, passwords, API keys, or personal details.
