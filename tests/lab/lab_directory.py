"""The lab's identity directory: one person who sees everyone, on the in-memory provider."""

from batten.capabilities import DirectoryBindingConfig
from batten.directory import GroupIdentity, UserIdentity
from batten.directory.memory import FixturePerson, MemoryIdentityDirectory


def directory_binding() -> DirectoryBindingConfig:
    directory = MemoryIdentityDirectory(
        [
            FixturePerson(
                UserIdentity("1", "sam", "sam", "Sam", True), ("g-1",), "all"
            ),
            FixturePerson(UserIdentity("2", "kim", "kim", "Kim", True)),
        ],
        [GroupIdentity("g-1", "Reviewers")],
    )
    return DirectoryBindingConfig(directory, directory.own_id)
