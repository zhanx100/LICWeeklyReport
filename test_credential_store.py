import ctypes
import unittest
from ctypes import wintypes
from unittest.mock import patch

import credential_store


class FakeCredentialManager:
    def __init__(self):
        self.blob = None
        self.buffer = None
        self.credential = None
        self.target = None
        self.persist = None

    def CredReadW(self, target, _credential_type, _flags, output):
        self.target = target
        if self.blob is None:
            ctypes.set_last_error(credential_store._ERROR_NOT_FOUND)
            return False

        self.buffer = ctypes.create_string_buffer(self.blob, len(self.blob))
        self.credential = credential_store._CREDENTIALW()
        self.credential.CredentialBlobSize = len(self.blob)
        self.credential.CredentialBlob = ctypes.cast(
            self.buffer,
            wintypes.LPVOID,
        )
        pointer = ctypes.pointer(self.credential)
        ctypes.cast(
            output,
            ctypes.POINTER(ctypes.POINTER(credential_store._CREDENTIALW)),
        )[0] = pointer
        return True

    def CredWriteW(self, credential_pointer, _flags):
        credential = ctypes.cast(
            credential_pointer,
            ctypes.POINTER(credential_store._CREDENTIALW),
        ).contents
        self.target = credential.TargetName
        self.persist = credential.Persist
        self.blob = ctypes.string_at(
            credential.CredentialBlob,
            credential.CredentialBlobSize,
        )
        return True

    def CredFree(self, _credential_pointer):
        return None


class CredentialStoreTests(unittest.TestCase):
    def test_pat_is_saved_and_loaded_for_the_expected_target(self):
        api = FakeCredentialManager()
        with patch(
            "credential_store._credential_manager_api",
            return_value=api,
        ):
            credential_store.save_azure_devops_pat(" test-pat ")
            loaded_pat = credential_store.load_azure_devops_pat()

        self.assertEqual(loaded_pat, "test-pat")
        self.assertEqual(api.target, credential_store.AZURE_DEVOPS_PAT_TARGET)
        self.assertEqual(
            api.persist,
            credential_store._CRED_PERSIST_LOCAL_MACHINE,
        )

    def test_missing_pat_returns_none(self):
        api = FakeCredentialManager()
        with patch(
            "credential_store._credential_manager_api",
            return_value=api,
        ):
            self.assertIsNone(credential_store.load_azure_devops_pat())

    def test_empty_pat_is_rejected(self):
        with self.assertRaises(ValueError):
            credential_store.save_azure_devops_pat("  ")


if __name__ == "__main__":
    unittest.main()
