//! What the Python tests cannot reach: a failure, a change by somebody else or a kill at one certain step.

mod kill;
mod repos;

use std::cell::RefCell;
use std::fs;
use std::io::{self, ErrorKind};
use std::os::unix::fs::PermissionsExt;
use std::path::Path;
use std::time::{Duration, Instant};

use crate::base::base;
use crate::disk;
use crate::donor::shared_paths;
use crate::git::Git;
use crate::place::{Prepared, discard, link_shared, literal};
use kill::whole;
use repos::{Repos, git, write};

type Hook = Box<dyn FnMut(&str, &Path) -> io::Result<()>>;

thread_local! {
    static HOOK: RefCell<Option<Hook>> = const { RefCell::new(None) };
}

/// Called by `disk` before each operation.
pub fn step(operation: &str, path: &Path) -> io::Result<()> {
    // Taken out meanwhile, because a hook may use `disk` itself.
    let Some(mut hook) = HOOK.take() else {
        return Ok(());
    };
    let answer = hook(operation, path);
    HOOK.set(Some(hook));
    answer
}

fn hook(run: impl FnMut(&str, &Path) -> io::Result<()> + 'static) {
    HOOK.set(Some(Box::new(run)));
}

fn denied() -> io::Error {
    ErrorKind::PermissionDenied.into()
}

fn link(repos: &Repos, checkout: &Path) -> Prepared {
    link_shared(&Git::default(), &repos.donor, checkout)
}

// The base

#[test]
fn a_failed_question_for_the_default_branch_is_noted_even_when_the_fetch_works() {
    let repos = Repos::new();
    let tip = repos.advance_origin();
    let silent = repos.git_that("case \"$*\" in *ls-remote*) exit 128;; esac");
    let found = base(&silent, &repos.donor, None, Duration::from_secs(60));
    assert_eq!(
        (found.commit, found.reference.as_deref()),
        (Some(tip), Some("origin/main"))
    );
    assert!(
        found
            .note
            .unwrap()
            .starts_with("Could not ask origin for its default branch")
    );
}

#[test]
fn the_question_and_the_fetch_share_one_time_limit() {
    let repos = Repos::new();
    let slow = repos.git_that("case \"$*\" in *ls-remote*) sleep 4;; *fetch*) sleep 60;; esac");
    let start = Instant::now();
    let found = base(&slow, &repos.donor, None, Duration::from_secs(5));
    let spent = start.elapsed();
    assert!(
        found
            .note
            .unwrap()
            .starts_with("Could not fetch main from origin")
    );
    // With a limit each it would take 9 seconds.
    assert!(spent < Duration::from_secs(9), "{spent:?}");
}

// Which paths are shared

#[test]
fn only_folders_of_known_names_and_env_files_are_shared() {
    let repos = Repos::new();
    let web = repos.donor.join("apps/web");
    fs::create_dir_all(repos.donor.join(".env/bin")).unwrap(); // A virtualenv folder named .env.
    write(&web.join("node_modules"), "not a folder\n");
    write(&web.join(".env.local"), "SECRET=1\n");
    let checkout = repos.worktree("HEAD");
    assert_eq!(
        shared_paths(&Git::default(), &repos.donor, &checkout),
        ["apps/web/.env.local"]
    );
}

#[test]
fn a_wholly_ignored_folder_is_looked_into_only_when_the_worktree_has_it() {
    let repos = Repos::new();
    repos.commit(".gitignore", "node_modules\n.env\nconfig/\n");
    write(&repos.donor.join("config/deps/node_modules/a.txt"), "");
    write(&repos.donor.join("config/.env"), "SECRET=1\n");
    write(&repos.donor.join("config/.git/.env"), "X=1\n");
    let checkout = repos.worktree("HEAD");
    let git = Git::default();
    assert!(shared_paths(&git, &repos.donor, &checkout).is_empty());
    fs::create_dir(checkout.join("config")).unwrap();
    assert_eq!(
        shared_paths(&git, &repos.donor, &checkout),
        ["config/.env", "config/deps/node_modules"]
    );
}

#[test]
fn a_virtualenv_that_ignores_itself_is_listed_once() {
    let repos = Repos::new();
    repos.commit(".gitignore", ".env\n");
    write(&repos.donor.join(".venv/.gitignore"), "*\n");
    write(&repos.donor.join(".venv/.env"), "X=1\n");
    let checkout = repos.worktree("HEAD");
    assert_eq!(
        shared_paths(&Git::default(), &repos.donor, &checkout),
        [".venv"]
    );
}

#[test]
fn a_failing_git_shares_nothing() {
    let repos = Repos::new();
    write(&repos.donor.join(".env"), "SECRET=1\n");
    let checkout = repos.worktree("HEAD");
    let broken = repos.git_that("case \"$*\" in *ls-files*) exit 128;; esac");
    assert!(
        link_shared(&broken, &repos.donor, &checkout)
            .placed
            .is_empty()
    );
}

// Links

#[test]
fn nothing_is_written_through_a_tracked_link_even_for_a_moment() {
    let repos = Repos::new();
    let outside = repos.root.join("outside");
    fs::create_dir(&outside).unwrap();
    git(&repos.donor, &["checkout", "-qb", "linked"]);
    git(&repos.donor, &["rm", "-rq", "apps/web"]);
    fs::create_dir_all(repos.donor.join("apps")).unwrap();
    std::os::unix::fs::symlink(&outside, repos.donor.join("apps/web")).unwrap();
    git(&repos.donor, &["add", "apps/web"]);
    git(&repos.donor, &["commit", "-qm", "link apps/web"]);
    git(&repos.donor, &["checkout", "-q", "main"]);
    repos.folders(&["apps/web/node_modules", "node_modules"]);
    let checkout = repos.worktree("linked");
    let inside = checkout.clone();
    hook(move |operation, path| {
        assert!(
            !path.starts_with(inside.join("apps")),
            "{operation} {path:?}"
        );
        Ok(())
    });
    assert_eq!(link(&repos, &checkout).placed, ["node_modules"]);
    assert_eq!(fs::read_dir(outside).unwrap().count(), 0);
}

#[test]
fn a_link_that_fails_leaves_the_others_and_stays_out() {
    let repos = Repos::new();
    repos.commit(".gitignore", "node_modules/\n.env\n");
    repos.folders(&["apps/web/node_modules", "node_modules"]);
    let checkout = repos.worktree("HEAD");
    let failing = checkout.join("apps/web/node_modules");
    hook(move |operation, path| match operation {
        "clone" => Err(ErrorKind::CrossesDevices.into()),
        "link" if path == failing => Err(denied()),
        _ => Ok(()),
    });
    assert_eq!(link(&repos, &checkout).placed, ["node_modules"]);
    assert_eq!(git(&checkout, &["status", "--porcelain"]), "");
    assert_eq!(repos.excluded(), "/node_modules\n");
}

#[test]
fn a_path_that_cannot_be_hidden_never_enters_the_worktree() {
    // Git does not say where info/exclude is, it cannot be written, or a line in it does not help.
    for (script, writable) in [
        ("case \"$*\" in *--git-path*) exit 128;; esac", true),
        ("", false),
        ("case \"$*\" in *check-ignore*) exit 1;; esac", true),
    ] {
        let repos = Repos::new();
        repos.commit(".gitignore", "node_modules/\n");
        repos.folders(&["apps/web/node_modules"]);
        let checkout = repos.worktree("HEAD");
        let inside = checkout.clone();
        hook(move |operation, path| match operation {
            "clone" => Err(ErrorKind::CrossesDevices.into()),
            "append" if !writable => Err(denied()),
            "link" => {
                assert!(!path.starts_with(&inside));
                Ok(())
            }
            _ => Ok(()),
        });
        let done = link_shared(&repos.git_that(script), &repos.donor, &checkout);
        assert!(done.placed.is_empty());
        assert_eq!(repos.excluded(), "");
        assert_eq!(git(&checkout, &["status", "--porcelain"]), "");
    }
}

#[test]
fn half_a_clone_never_enters_the_worktree() {
    let repos = Repos::new();
    repos.commit(".gitignore", "node_modules/\ntarget/\n");
    repos.folders(&["node_modules", "target"]);
    let donor = whole(&repos.donor);
    let checkout = repos.worktree("HEAD");
    let beside = repos.root.clone();
    hook(move |operation, path| {
        if operation != "clone" {
            return Ok(());
        }
        // What a clone left when it failed: files in read-only folders, and locked where the system can lock them.
        let staging = repos::beside(&beside).pop().unwrap();
        let mut copies: Vec<_> = fs::read_dir(staging)
            .unwrap()
            .map(|entry| entry.unwrap().path())
            .collect();
        copies.retain(|copy| fs::read_dir(copy).unwrap().count() == 0);
        let folder = copies
            .pop()
            .unwrap()
            .join(path.file_name().unwrap())
            .join("locked");
        write(&folder.join("a.txt"), "partial\n");
        #[cfg(target_os = "macos")]
        assert!(
            std::process::Command::new("chflags")
                .arg("uchg")
                .arg(folder.join("a.txt"))
                .status()
                .unwrap()
                .success()
        );
        fs::set_permissions(&folder, fs::Permissions::from_mode(0o555)).unwrap();
        Err(io::Error::from_raw_os_error(libc::EIO))
    });
    assert_eq!(link(&repos, &checkout).placed, ["node_modules"]);
    assert!(checkout.join("node_modules").is_symlink());
    assert!(!disk::exists(&checkout.join("target")));
    assert!(repos::beside(&repos.root).is_empty());
    assert!(donor == whole(&repos.donor));
}

#[test]
fn exclude_patterns_are_literal() {
    assert_eq!(literal("apps/[id]/a*?\\b"), "/apps/\\[id\\]/a\\*\\?\\\\b");
    assert_eq!(literal("a b  "), "/a b\\ \\ ");
}

// Discarding

#[test]
fn a_path_that_leads_out_of_the_worktree_is_refused_before_anything_is_moved() {
    let repos = Repos::new();
    repos.folders(&["node_modules"]);
    let checkout = repos.worktree("HEAD");
    let good = checkout.join("node_modules");
    write(&good.join("a.txt"), "clone\n");
    let (donor, worktree) = (whole(&repos.donor), whole(&checkout));
    for bad in [
        checkout.join("../donor/node_modules"),
        checkout.join("node_modules/../../donor/node_modules"),
        checkout.join("../donor/missing"),
        repos.donor.join("node_modules"),
        checkout.clone(),
    ] {
        let at = disk::identity(&bad).unwrap_or(disk::identity(&good).unwrap());
        let clones = [(good.clone(), disk::identity(&good).unwrap()), (bad, at)];
        let bad = &clones[1].0;
        let answer = discard(&checkout, &clones);
        assert!(donor == whole(&repos.donor), "{bad:?}");
        assert!(worktree == whole(&checkout), "{bad:?}");
        assert!(repos::beside(&repos.root).is_empty(), "{bad:?}");
        let error = answer.unwrap_err().to_string();
        assert!(error.contains("not a folder of the worktree"), "{error}");
    }
}

/// Clones, which need APFS.
#[cfg(target_os = "macos")]
mod clones {
    use std::os::unix::fs::symlink;
    use std::process::Command;

    use super::*;
    use crate::disk::Identity;

    /// Cloning fails for this folder of the donor, as it does across volumes.
    fn no_clone_of(name: &'static str) {
        hook(
            move |operation, path| match operation == "clone" && path.ends_with(name) {
                true => Err(ErrorKind::CrossesDevices.into()),
                false => Ok(()),
            },
        );
    }

    fn target(path: &Path) -> std::path::PathBuf {
        fs::read_link(path).unwrap()
    }

    #[test]
    fn a_clone_reports_the_systems_error() {
        let repos = Repos::new();
        let there = repos.root.join("there");
        fs::create_dir(&there).unwrap();
        let error = |source: &Path, end: &Path| disk::clone(source, end).unwrap_err().kind();
        assert_eq!(
            error(&repos.root.join("missing"), &repos.root.join("copy")),
            ErrorKind::NotFound
        );
        assert_eq!(error(&repos.donor, &there), ErrorKind::AlreadyExists);
    }

    #[test]
    fn a_clone_that_cannot_be_hidden_never_enters_the_worktree() {
        let repos = Repos::new();
        git(&repos.donor, &["branch", "older"]);
        repos.commit(".gitignore", "target/\n");
        repos.folders(&["target"]);
        let donor = whole(&repos.donor);
        let checkout = repos.worktree("older");
        hook(|operation, _| match operation {
            "append" => Err(denied()),
            "move" => panic!("moved before Git ignores it"),
            _ => Ok(()),
        });
        assert!(link(&repos, &checkout).placed.is_empty());
        assert!(!disk::exists(&checkout.join("target")));
        assert_eq!(git(&checkout, &["status", "--porcelain"]), "");
        assert!(donor == whole(&repos.donor));
    }

    #[test]
    fn a_failed_placement_takes_its_exclude_line_back() {
        for before in ["/mine", "/target\n"] {
            let repos = Repos::new();
            git(&repos.donor, &["branch", "older"]);
            repos.commit(".gitignore", "target/\n");
            repos.folders(&["target"]);
            let checkout = repos.worktree("older");
            write(&repos.exclude(), before);
            hook(|operation, _| match operation {
                "move" => Err(ErrorKind::AlreadyExists.into()),
                _ => Ok(()),
            });
            assert!(link(&repos, &checkout).placed.is_empty());
            assert_eq!(repos.excluded(), before);
        }
    }

    #[test]
    fn a_slash_after_the_donors_path_in_a_virtualenv_stays() {
        let repos = Repos::new();
        repos.commit(".gitignore", ".venv/\n");
        let text = |root: &Path| {
            let root = root.display();
            format!("'{root}/' + 'src'\n\"{root}/.\"\n{root}//\n{root}\n")
        };
        write(&repos.donor.join(".venv/bin/tool"), &text(&repos.donor));
        let checkout = repos.worktree("HEAD");
        assert_eq!(link(&repos, &checkout).placed, [".venv"]);
        assert_eq!(
            fs::read_to_string(checkout.join(".venv/bin/tool")).unwrap(),
            text(&checkout)
        );
    }

    #[test]
    fn links_through_a_linked_folder_never_reach_the_donor() {
        let repos = Repos::new();
        repos.commit(".gitignore", "node_modules/\ntarget/\n.build/\n");
        repos.folders(&["node_modules/pkg", "target", ".build"]);
        symlink("../apps/web", repos.donor.join("node_modules/web")).unwrap();
        symlink("../node_modules/web", repos.donor.join("target/web")).unwrap(); // Has a counterpart in the worktree.
        symlink("../node_modules/pkg", repos.donor.join(".build/deps")).unwrap(); // Can only be the shared folder.
        let donor = whole(&repos.donor);
        let checkout = repos.worktree("HEAD");
        no_clone_of("node_modules");
        assert_eq!(link(&repos, &checkout).placed, ["node_modules", "target"]);
        assert_eq!(
            target(&checkout.join("node_modules")),
            repos.donor.join("node_modules")
        );
        assert_eq!(
            target(&checkout.join("target/web")),
            checkout.join("apps/web")
        );
        assert!(!disk::exists(&checkout.join(".build")));
        assert!(donor == whole(&repos.donor));
    }

    #[test]
    fn a_folder_that_falls_back_takes_those_that_lead_through_it_along() {
        let repos = Repos::new();
        repos.commit(".gitignore", "node_modules/\ntarget/\n");
        repos.folders(&["apps/web/node_modules/pkg", "node_modules/pkg", "target"]);
        symlink(
            "../apps/web/node_modules/pkg",
            repos.donor.join("node_modules/web"),
        )
        .unwrap();
        symlink("../node_modules/pkg", repos.donor.join("target/deps")).unwrap();
        let checkout = repos.worktree("HEAD");
        no_clone_of("apps/web/node_modules");
        assert_eq!(
            link(&repos, &checkout).placed,
            ["apps/web/node_modules", "node_modules"]
        );
        assert_eq!(
            target(&checkout.join("node_modules")),
            repos.donor.join("node_modules")
        );
    }

    #[test]
    fn paths_that_differ_only_in_case_are_kept_apart() {
        let repos = Repos::new();
        let (volume, image) = (
            repos.root.join("volume"),
            repos.root.join("image.sparseimage"),
        );
        fs::create_dir(&volume).unwrap();
        let hdiutil = |args: &[&str]| {
            assert!(
                Command::new("hdiutil")
                    .args(args)
                    .status()
                    .unwrap()
                    .success(),
                "{args:?}"
            );
        };
        let (place, file) = (volume.to_str().unwrap(), image.to_str().unwrap());
        let kind = ["-type", "SPARSE", "-fs", "Case-sensitive APFS", file];
        hdiutil(&[&["create", "-quiet", "-size", "60m"], &kind[..]].concat());
        hdiutil(&["attach", "-quiet", "-nobrowse", "-mountpoint", place, file]);
        let checked = std::panic::catch_unwind(|| {
            let (donor, checkout) = (volume.join("donor"), volume.join("wt"));
            git(
                &volume,
                &[
                    "clone",
                    "-q",
                    repos.donor.to_str().unwrap(),
                    donor.to_str().unwrap(),
                ],
            );
            write(&donor.join(".gitignore"), "node_modules/\ntarget/\n");
            for name in ["A", "a"] {
                write(&donor.join(name).join("package.json"), "{}\n");
                write(&donor.join(name).join("node_modules/a.txt"), "donor\n");
            }
            git(&donor, &["add", "."]);
            git(&donor, &["commit", "-qm", "A and a"]);
            fs::create_dir(donor.join("target")).unwrap();
            symlink("../A/node_modules", donor.join("target/deps")).unwrap();
            git(
                &donor,
                &[
                    "worktree",
                    "add",
                    "-q",
                    "-b",
                    "meridian/t",
                    checkout.to_str().unwrap(),
                ],
            );
            no_clone_of("A/node_modules");
            let done = link_shared(&Git::default(), &donor, &checkout);
            assert_eq!(done.placed, ["A/node_modules", "a/node_modules"]);
            assert_eq!(done.clones.len(), 1);
            assert!(!checkout.join("a/node_modules").is_symlink());
        });
        hdiutil(&["detach", "-quiet", "-force", place]);
        checked.unwrap();
    }

    #[test]
    fn a_folder_that_somebody_created_meanwhile_is_kept() {
        // One is there before the check just before the move, the other only after it.
        for (moment, own) in [
            ("clone", true),
            ("clone", false),
            ("move", true),
            ("move", false),
        ] {
            let repos = Repos::new();
            repos.commit(".gitignore", "node_modules/\ntarget/\n");
            repos.folders(&["node_modules", "target"]);
            let checkout = repos.worktree("HEAD");
            let theirs = repos.root.join("theirs");
            for name in ["node_modules", "target"] {
                fs::create_dir_all(theirs.join(name)).unwrap();
                if own {
                    write(&theirs.join(name).join("own.txt"), "mine\n");
                }
            }
            let made = ["node_modules", "target"].map(|name| whole(&theirs.join(name)));
            let (from, to) = (theirs.clone(), checkout.clone());
            hook(move |operation, path| {
                if operation == moment {
                    let name = path.file_name().unwrap();
                    fs::rename(from.join(name), to.join(name))?;
                }
                Ok(())
            });
            assert!(link(&repos, &checkout).placed.is_empty(), "{moment} {own}");
            // The same folders, by inode, with the same content.
            for name in ["node_modules", "target"] {
                fs::rename(checkout.join(name), theirs.join(name)).unwrap();
            }
            let kept = ["node_modules", "target"].map(|name| whole(&theirs.join(name)));
            assert!(made == kept, "{moment} {own}: {made:?} {kept:?}");
            assert!(repos::beside(&repos.root).is_empty());
        }
    }

    #[test]
    fn without_a_temporary_folder_links_are_still_made() {
        // None at all, or none for the clones in it.
        for allowed in [0, 1] {
            let repos = Repos::new();
            repos.commit(".gitignore", "node_modules/\ntarget/\n.env\n");
            repos.folders(&["node_modules", "target"]);
            write(&repos.donor.join(".env"), "SECRET=1\n");
            let checkout = repos.worktree("HEAD");
            let mut made = 0;
            hook(move |operation, _| {
                made += usize::from(operation == "make_temporary");
                if operation == "make_temporary" && made > allowed {
                    Err(denied())
                } else {
                    Ok(())
                }
            });
            assert_eq!(link(&repos, &checkout).placed, [".env", "node_modules"]);
            assert!(checkout.join("node_modules").is_symlink());
            assert!(repos::beside(&repos.root).is_empty());
        }
    }

    #[test]
    fn a_temporary_folder_that_cannot_be_deleted_is_reported() {
        let repos = Repos::new();
        repos.commit(".gitignore", "target/\n");
        repos.folders(&["target"]);
        let checkout = repos.worktree("HEAD");
        hook(|operation, _| {
            if operation == "remove" {
                Err(denied())
            } else {
                Ok(())
            }
        });
        let done = link(&repos, &checkout);
        assert_eq!(done.placed, ["target"]);
        let left = repos::beside(&repos.root).pop().unwrap();
        let note = format!(
            "Could not delete Meridian's temporary folder {}. It is safe to delete.",
            left.display()
        );
        assert_eq!(done.notes, [note]);
        assert_eq!(git(&checkout, &["status", "--porcelain"]), "");
    }

    #[test]
    fn a_parent_replaced_after_the_check_never_leads_the_deletion_to_the_donor() {
        let repos = Repos::new();
        repos.commit(".gitignore", "node_modules/\n");
        let names = ["apps/web/node_modules", "node_modules"];
        repos.folders(&names);
        let checkout = repos.worktree("HEAD");
        let clones: Vec<(_, Identity)> = link(&repos, &checkout)
            .clones
            .into_iter()
            .map(|(name, id)| (checkout.join(name), id))
            .collect();
        assert_eq!(clones.len(), 2);
        let (apps, donor) = (checkout.join("apps"), repos.donor.join("apps/web"));
        hook(move |operation, path| {
            if operation == "take" && path.starts_with(&apps) {
                fs::rename(apps.join("web"), apps.join("moved"))?;
                symlink(&donor, apps.join("web"))?;
            }
            Ok(())
        });
        discard(&checkout, &clones).unwrap_err();
        for name in names {
            assert_eq!(
                fs::read_to_string(repos.donor.join(name).join("a.txt")).unwrap(),
                "donor\n"
            );
        }
    }
}
