#!/usr/bin/env python3
import argparse
import os
import sys
import zipfile
import shutil
import tarfile
from pathlib import PurePosixPath
import requests
import subprocess
import tempfile
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

def die(msg, code=1):
	print(msg, file=sys.stderr)
	sys.exit(code)


def read_token():
	path = os.path.expanduser("~/.mauri")
	if not os.path.exists(path):
		die(f"Token file not found: {path}\nCreate it with your GitHub PAT (classic).")
	with open(path, "r") as f:
		token = f.read().strip()
	if not token:
		die(f"Token file {path} is empty.")
	return token


def gh_get(url: str, token: str, params=None):
	headers = {
		"Authorization": f"Bearer {token}",
		"Accept":        "application/vnd.github+json",
		"User-Agent":    "gemc-ci-fetcher",
		"X-GitHub-Api-Version": "2022-11-28",
	}

	session = requests.Session()
	retry = Retry(
		total=5,
		connect=5,
		read=5,
		status=5,
		backoff_factor=1.5,
		status_forcelist=[429, 500, 502, 503, 504],
	)
	adapter = HTTPAdapter(max_retries=retry)
	session.mount("https://", adapter)
	session.mount("http://", adapter)

	try:
		r = session.get(url, headers=headers, params=params, timeout=(20, 60))
	except requests.exceptions.RequestException as e:
		die(f"GitHub request failed for {url}\nError: {e}")

	if r.status_code == 401:
		die("Failed to authenticate with GitHub (401). Check the token in ~/.mauri.")

	r.raise_for_status()
	return r


def download_artifact_zip(download_url: str, token: str, artifact_name: str, output_dir="."):
	session = requests.Session()

	api_headers = {
		"Authorization":        f"Bearer {token}",
		"Accept":               "application/vnd.github+json",
		"X-GitHub-Api-Version": "2022-11-28",
		"User-Agent":           "gemc-ci-fetcher",
	}

	# 1) Ask GitHub API for the redirect target (no auto-redirect)
	r = session.get(download_url, headers=api_headers, allow_redirects=False, timeout=(30, 60))
	if r.status_code == 401:
		die("401 downloading artifact redirect: token may be expired/revoked/not renewed.\n"
		    f"Response: {r.text}")
	r.raise_for_status()

	if r.status_code not in (301, 302, 307, 308) or "Location" not in r.headers:
		die(f"Expected redirect for artifact download, got HTTP {r.status_code}.\nResponse: {r.text}")

	direct_url = r.headers["Location"]

	# GitHub wraps the install tarball in a ZIP. Unpack the tarball's single
	# package directory directly into the selected installation prefix.
	with tempfile.TemporaryDirectory(prefix="gemc-artifact-") as tmp:
		zip_path = os.path.join(tmp, "artifact.zip")
		subprocess.run([
			"curl", "-L", "--fail", "--retry", "2", "--retry-delay", "1",
			"--connect-timeout", "20", "--max-time", "600", "-o", zip_path, direct_url,
		], check=True)
		with zipfile.ZipFile(zip_path) as zf:
			archives = [name for name in zf.namelist() if name.endswith(".tar.gz")]
			if len(archives) != 1:
				die(f"Expected one install tarball in {artifact_name}, found {len(archives)}.")
			tar_path = os.path.join(tmp, "install.tar.gz")
			with zf.open(archives[0]) as src, open(tar_path, "wb") as dst:
				shutil.copyfileobj(src, dst)

		with tarfile.open(tar_path, "r:gz") as tf:
			members = tf.getmembers()
			roots = set()
			for member in members:
				path = PurePosixPath(member.name)
				if path.is_absolute() or ".." in path.parts or not path.parts:
					die(f"Invalid tarball member: {member.name}")
				roots.add(path.parts[0])
			if len(roots) != 1:
				die("Expected a single package directory in the install tarball.")

		os.makedirs(output_dir, exist_ok=True)
		subprocess.run([
			"tar", "-xzf", tar_path, "--strip-components=1", "--no-same-owner", "-C", output_dir,
		], check=True)

	print(f"Artifact '{artifact_name}' installed in {output_dir}.")


def select_artifact(repo, token, runs, name):
	for run in runs:
		run_id = run["id"]
		url = f"https://api.github.com/repos/{repo}/actions/runs/{run_id}/artifacts"
		named = []
		page = 1
		while True:
			params = {"per_page": 100, "page": page}
			batch = gh_get(url, token, params=params).json().get("artifacts", [])
			named.extend(a for a in batch if a.get("name") == name)
			if len(batch) < 100:
				break
			page += 1

		matches = [a for a in named if not a.get("expired", False)]
		if not matches:
			reason = "expired" if named else "missing"
			print(f"Skipping deploy run {run_id}: '{name}' is {reason}.")
			continue
		if len(matches) > 1:
			die(f"Deploy run {run_id} has {len(matches)} unexpired artifacts named '{name}'.")
		print(f"Using deploy run {run_id}: {run.get('html_url', '')}")
		return matches[0]
	die(f"No unexpired '{name}' in the last {len(runs)} successful deploy runs on main.")


def main():
	parser = argparse.ArgumentParser(description="Fetch a successful AlmaLinux GEMC deploy tarball from main.")
	parser.add_argument("os_type", choices=["almalinux"])
	parser.add_argument("--os-version", choices=["9.4", "10"], default="9.4")
	parser.add_argument("--arch", choices=["amd64", "arm64"], default="amd64")
	parser.add_argument("--tag", default="dev", help="GEMC image tag (default: dev).")
	parser.add_argument("--output", default=".", help="Installation directory (default: current directory).")
	args = parser.parse_args()

	token = read_token()
	repo = "gemc/clas12Tags"
	runs_url = f"https://api.github.com/repos/{repo}/actions/workflows/deploy.yml/runs"
	runs = gh_get(runs_url, token, params={
		"branch": "main", "status": "success", "per_page": 100,
	}).json().get("workflow_runs", [])
	successful = [r for r in runs if r.get("head_branch") == "main"
	              and r.get("status") == "completed" and r.get("conclusion") == "success"]
	if not successful:
		die("No successful completed deploy runs found on main.")

	name = f"clas12tags-tarball-{args.tag}-almalinux-{args.os_version}-{args.arch}"
	artifact = select_artifact(repo, token, successful, name)
	print(f"Downloading {name}")
	download_artifact_zip(artifact["archive_download_url"], token, name, args.output)


if __name__ == "__main__":
	main()
