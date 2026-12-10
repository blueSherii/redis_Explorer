class RedisExplorer < Formula
  desc "Cross-platform desktop GUI for exploring, querying and managing Redis instances"
  homepage "https://github.com/blueSherii/redis_Explorer"
  url "https://github.com/blueSherii/redis_Explorer/releases/download/v0.1.0/redis_explorer-v0.1.0-macos-arm64.zip"
  sha256 "631511c5779fb53d0091c708ec30e3eeb957572de48339f2f62b10188fdf725d"
  license "MIT"

  def install
    bin.install "redis_explorer"
  end

  test do
    assert_match version.to_s, shell_output("#{bin}/redis_explorer --version")
  end
end
