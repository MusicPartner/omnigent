// release-profiles.json names the upstream commits the fork builds on: the "release" entry moves
// at a release cut, the rolling entry nightly. fork-test-files.py uses the newest one in HEAD.
export function validateReleaseProfiles(data) {
  for (const { ref, targetStableSHA } of data.profiles) {
    if (!/^[0-9a-f]{40}$/.test(targetStableSHA)) {
      throw new Error(`Release profile ${ref} needs a full lowercase Git SHA.`);
    }
  }
  return data;
}
