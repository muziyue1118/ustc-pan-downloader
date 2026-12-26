"""Shared domain types. Remote paths use '/' with no leading slash. Empty path = root."""
from dataclasses import dataclass, field
from typing import Callable
from threading import Event

class Problem(Exception): pass
class LoginRequired(Problem): pass
class Cancelled(Problem): pass

Progress = Callable[[str, int, int, int, int, int], None]
# phase description, processed files, total files (0 if unknown), processed bytes, total bytes, received bytes (not speed)
def noop(*a): pass

@dataclass(frozen=True, slots=True)
class Repo:
    id:str
    name:str
    size:int=0
    encrypted:bool=False
    mtime:int=0

@dataclass(frozen=True, slots=True)
class Entry:
    path:str
    is_dir:bool
    size:int=0
    mtime:int=0
    oid:str=''

@dataclass(slots=True)
class Snapshot:
    repo:Repo
    head:str
    dirs:dict[str,int]  # relative dir path -> mtime
    files:dict[str,Entry]  # relative path -> entry
    blocks:dict[str,list[str]]  # file oid -> ordered block ids
    maps:dict[str,list[int]]  # file oid -> block sizes, required only for multiblock files
    def lengths(self,item):
        return self.maps[item.oid] if item.oid in self.maps else ([item.size] if item.size else [])

@dataclass(slots=True)
class Plan:
    snapshot:Snapshot
    root:str     # absolute, maps to library root
    missing:list[str]=field(default_factory=list)
    same:list[str]=field(default_factory=list)
    conflicts:dict[str,object]=field(default_factory=dict) # path -> local fingerprint
    errors:dict[str,str]=field(default_factory=dict)
    actions:dict[str,str]=field(default_factory=dict)  # 'skip', 'overwrite', 'copy' defaults skip
    account:str=''

@dataclass(slots=True)
class Result:
    written:int=0
    verified:int=0  # newly written files verified
    same:int=0
    skipped:int=0
    received:int=0
    failed:dict[str,str]=field(default_factory=dict)
    copies:dict[str,str]=field(default_factory=dict)
    cancelled:bool=False
    changed:bool=False  # remote version changed
