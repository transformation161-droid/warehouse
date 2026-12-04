"""Catalog contracts measured on isolated PostgreSQL 17.5, search_path=ksu,pg_catalog.

Only public application function/policy hashes; no customer schema or row contents.
"""
CONTRACTS = {
  "legacy-no-inventory": {
    "functions": {
      "accessible": "436d6e79d11c615d604438337e5a85f4eb418c853d0c599fe60cb7f80c609136",
      "record_guard": "8929b425805c0581b3de096aee321fbc5132acc1afcb2a1d24016912024b0d4f",
      "site_passport_version": None,
      "viewer_records": "909df8443810f21ecd4ab62fad822680d2a08e6c3e4ca14f9aee438b85e4662b",
      "viewer_media_links": "25f2b5323b6305e09a76602806b97c84e08fbcb3cba20a38e9a31027bd65e4cd",
      "viewer_media": "d1d59430f6e78bc4e2122afbfb511586d5309379daa1420871219ecd54679696",
      "viewer_read_version": "ebbb5b332060a3ede7047bd7528883b0a560e729848f9feb8ff742145e909b01"
    },
    "policies": {
      "audit_read": "d1f64f00bd682e565a63cc9aa62dde0ab1e850591f825228eba0f843b01e13b3",
      "records_update": "b67497253553e6fd2d52ff9727bf1007780fc139c1c85c77f5661005fcde254d"
    }
  },
  "legacy-inventory": {
    "functions": {
      "accessible": "436d6e79d11c615d604438337e5a85f4eb418c853d0c599fe60cb7f80c609136",
      "record_guard": "b1667d4ea6364e1bcc774e0ddffdb9ac98cea740a99cbdbf50f6bf508e80d866",
      "site_passport_version": None,
      "viewer_records": "909df8443810f21ecd4ab62fad822680d2a08e6c3e4ca14f9aee438b85e4662b",
      "viewer_media_links": "25f2b5323b6305e09a76602806b97c84e08fbcb3cba20a38e9a31027bd65e4cd",
      "viewer_media": "d1d59430f6e78bc4e2122afbfb511586d5309379daa1420871219ecd54679696",
      "viewer_read_version": "ebbb5b332060a3ede7047bd7528883b0a560e729848f9feb8ff742145e909b01"
    },
    "policies": {
      "audit_read": "d1f64f00bd682e565a63cc9aa62dde0ab1e850591f825228eba0f843b01e13b3",
      "records_update": "01a2511c293577230db4fcd2f0e1646a638dbddd56ac470a77b2677eeb089035"
    }
  },
  "installed-inventory": {
    "functions": {
      "accessible": "9b984cc8e68420ed8907d1bca65c116221514b94ff9c5b92af5926c049ab6ec0",
      "record_guard": "c205b3d8f50a46af78e798b58ebc146985b29c952156a4e7bd9141d97e8b7acb",
      "site_passport_version": "e004ebd5b5532a4b85984a62f8ad48a81aa3460c1ca07701f386135d72cdecf5",
      "viewer_records": "8f9f7627790dffc9c26df2b33ef20cdf239a9f22c5a56d5989bb2d3e5495f4e9",
      "viewer_media_links": "25f2b5323b6305e09a76602806b97c84e08fbcb3cba20a38e9a31027bd65e4cd",
      "viewer_media": "d1d59430f6e78bc4e2122afbfb511586d5309379daa1420871219ecd54679696",
      "viewer_read_version": "ebbb5b332060a3ede7047bd7528883b0a560e729848f9feb8ff742145e909b01"
    },
    "policies": {
      "audit_read": "455e0fb9075a3f64ca34c101a12642759d8d2d735fc761184c6701fb3a46bb1e",
      "records_update": "b698ea3e6c06dbfe5e7c94985192e3a2e7e80b63082b955b9c3b798a58fa88f4"
    }
  },
  "installed-no-inventory": {
    "functions": {
      "accessible": "9b984cc8e68420ed8907d1bca65c116221514b94ff9c5b92af5926c049ab6ec0",
      "record_guard": "d05a71170fbef6ba84a311f30e930811a46c81a7d30815c8a62698ff5c05a030",
      "site_passport_version": "e004ebd5b5532a4b85984a62f8ad48a81aa3460c1ca07701f386135d72cdecf5",
      "viewer_records": "8f9f7627790dffc9c26df2b33ef20cdf239a9f22c5a56d5989bb2d3e5495f4e9",
      "viewer_media_links": "25f2b5323b6305e09a76602806b97c84e08fbcb3cba20a38e9a31027bd65e4cd",
      "viewer_media": "d1d59430f6e78bc4e2122afbfb511586d5309379daa1420871219ecd54679696",
      "viewer_read_version": "ebbb5b332060a3ede7047bd7528883b0a560e729848f9feb8ff742145e909b01"
    },
    "policies": {
      "audit_read": "455e0fb9075a3f64ca34c101a12642759d8d2d735fc761184c6701fb3a46bb1e",
      "records_update": "0b5da2dae0e37adace55676683a439263200a47ecd9288f76a5165657ebf4e59"
    }
  }
}
