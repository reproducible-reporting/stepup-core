Steps that need a directory below the regular file `sub` fail without running their command,
with a message that names the directory and the file that blocks it, on every platform.
This holds for the parent directory of an output, for a working directory,
and for an output declared with `amend()`, which receives the message as a `PathError`.
The director carries on with the other steps.
