class RedisExplorer < Formula
  desc "Cross-platform desktop GUI for exploring, querying and managing Redis instances"
  homepage "https://github.com/blueSherii/redis_Explorer"
  url "https://github.com/blueSherii/redis_Explorer/releases/download/v0.1.0/redis_explorer-0.1.0-macos-arm64.zip"
  # PLACEHOLDER: replace with the SHA-256 of the published zip asset before
  # tagging the release, per src/packaging/homebrew-spec.md sections 2-3
  # (the asset does not exist until release.yaml adds the zip/rename step).
  sha256 "0000000000000000000000000000000000000000000000000000000000000000"
  license "MIT"

  def install
    bin.install "redis_explorer"
  end

  test do
    assert_match version.to_s, shell_output("#{bin}/redis_explorer --version")
  end
end
