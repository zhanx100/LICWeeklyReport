"""Store an Azure DevOps PAT in the current Windows user's Credential Manager."""

import ctypes
import os
from ctypes import wintypes


AZURE_DEVOPS_PAT_TARGET = "LICTestingReportPublisher/AzureDevOps/aspentechnology"
_CRED_TYPE_GENERIC = 1
_CRED_PERSIST_LOCAL_MACHINE = 2
_CRED_MAX_CREDENTIAL_BLOB_SIZE = 512
_ERROR_NOT_FOUND = 1168


class _FILETIME(ctypes.Structure):
    _fields_ = [
        ("dwLowDateTime", wintypes.DWORD),
        ("dwHighDateTime", wintypes.DWORD),
    ]


class _CREDENTIALW(ctypes.Structure):
    _fields_ = [
        ("Flags", wintypes.DWORD),
        ("Type", wintypes.DWORD),
        ("TargetName", wintypes.LPWSTR),
        ("Comment", wintypes.LPWSTR),
        ("LastWritten", _FILETIME),
        ("CredentialBlobSize", wintypes.DWORD),
        ("CredentialBlob", wintypes.LPVOID),
        ("Persist", wintypes.DWORD),
        ("AttributeCount", wintypes.DWORD),
        ("Attributes", wintypes.LPVOID),
        ("TargetAlias", wintypes.LPWSTR),
        ("UserName", wintypes.LPWSTR),
    ]


def _credential_manager_api():
    if os.name != "nt":
        raise OSError("Azure DevOps credentials can only be stored on Windows.")

    api = ctypes.WinDLL("Advapi32.dll", use_last_error=True)
    api.CredReadW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.POINTER(_CREDENTIALW)),
    ]
    api.CredReadW.restype = wintypes.BOOL
    api.CredWriteW.argtypes = [
        ctypes.POINTER(_CREDENTIALW),
        wintypes.DWORD,
    ]
    api.CredWriteW.restype = wintypes.BOOL
    api.CredFree.argtypes = [wintypes.LPVOID]
    api.CredFree.restype = None
    return api


def load_azure_devops_pat():
    api = _credential_manager_api()
    credential = ctypes.POINTER(_CREDENTIALW)()
    if not api.CredReadW(
        AZURE_DEVOPS_PAT_TARGET,
        _CRED_TYPE_GENERIC,
        0,
        ctypes.byref(credential),
    ):
        error = ctypes.get_last_error()
        if error == _ERROR_NOT_FOUND:
            return None
        raise ctypes.WinError(error)

    try:
        stored = credential.contents
        blob = ctypes.string_at(
            stored.CredentialBlob,
            stored.CredentialBlobSize,
        )
        return blob.decode("utf-8")
    finally:
        api.CredFree(ctypes.cast(credential, wintypes.LPVOID))


def save_azure_devops_pat(pat):
    pat = (pat or "").strip()
    if not pat:
        raise ValueError("An Azure DevOps PAT is required.")

    blob = pat.encode("utf-8")
    if len(blob) > _CRED_MAX_CREDENTIAL_BLOB_SIZE:
        raise ValueError("The Azure DevOps PAT is too long to store securely.")

    api = _credential_manager_api()
    blob_buffer = ctypes.create_string_buffer(blob, len(blob))
    credential = _CREDENTIALW(
        Type=_CRED_TYPE_GENERIC,
        TargetName=AZURE_DEVOPS_PAT_TARGET,
        Comment="LIC Testing Report Publisher Azure DevOps PAT",
        CredentialBlobSize=len(blob),
        CredentialBlob=ctypes.cast(blob_buffer, wintypes.LPVOID),
        Persist=_CRED_PERSIST_LOCAL_MACHINE,
        UserName="Azure DevOps PAT",
    )
    if not api.CredWriteW(ctypes.byref(credential), 0):
        raise ctypes.WinError(ctypes.get_last_error())
