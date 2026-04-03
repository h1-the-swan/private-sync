Create a command-line tool called `private-sync` using python. This is a tool to help me sync private files to external portable media or cloud drives, including stuff that is not committed to version control, but keeping the total size relatively small by ignoring large files and directories (but still keeping track of them).

## Functionality
- The command can be run on a single repository, either to a new target directory or an existing one to sync with.
- It will create a summary file `.private-sync` with which files it ignored as well as timestamp and other summary details.
- Alternatively, it can be run on a directory containing multiple repos, in which case it will create one summary file per repo.
- The goal is to keep the file size for a repo under a configurable threshold, default 50MB.
  - Also allow configuring a maximum size per individual file and per directory, but keep this dynamic by default.
- Do this by scanning recursively through directories, looking for large files and large directories.
- Keep track of which files/directories are excluded, and save them to `.private-sync` before syncing.
- Use `rsync` to sync by default, with best-practices options.
  - Allow the option of printing the rsync command to stdout, without running it.

## Code style
- This is a python library. Use best practices to structure it as you see fit.
  - Dependencies are allowed but keep it minimal.
- Use black for formatting, ruff for linting.
- Use pytest as a testing framework.

## Agent instructions
- Ask user for input if anything needs clarification.

## ITERATIVE UPDATES
Make changes across the entire project, modifying the planner strategy as needed:
- When considering directories to exclude, only consider leaf directories.
- Instead of creating a single `.private-sync` file, create a `.private-sync/` directory. Include the summary file in this directory.
- Instead of using a temporary file for the rsync exclusions, keep it as a file within `.private-sync/`
- Allow option for human readable output.
- Look at the error that the command gave, and fix it:
  - ```/usr/bin/rsync -a --delete --human-readable --stats --protect-args --exclude-from=/var/folders/my/yxlkbk497rqfckp235zx7pzc0000gn/T/private-sync-w6mxsqqm.txt /Users/jason/code/crossref/marple/ /Users/jason/code/crossref/.marple_private_sync/marple/
rsync: unrecognized option `--protect-args'```
- Make a more detailed README.md