//! The pure rules by the names that `pipeline.py` has for them: `{name, arguments}`.

use meridian_common::{Error, Result};
use serde_json::{Value, json};

use crate::run::{self, Document, Phase, Planned, Run};
use crate::view::{self, Around};
use crate::{read, text};

pub fn call(input: &Value) -> Result<Value> {
    let arguments = input["arguments"].as_array().map_or(&[][..], Vec::as_slice);
    let at = |index: usize| arguments.get(index).unwrap_or(&Value::Null);
    let word = |index: usize| at(index).as_str().ok_or("Expected a text.");
    let time = |index: usize| read::<f64>(at(index));
    let phase = |index: usize| read::<Phase>(at(index));
    let planned = |index: usize| read::<Vec<Planned>>(at(index));
    let some = || match at(0) {
        Value::Null => Ok(None),
        run => Run::read(&run.to_string())
            .map(Some)
            .ok_or_else(|| Error::from("This is no run.")),
    };
    let run = || some()?.ok_or_else(|| Error::from("Expected a run."));
    let name = text(input, "name")?;
    match name {
        "parse_plan_tasks" => Ok(json!(run::plan_tasks(word(0)?))),
        "slug_name" => Ok(json!(crate::text::slug(word(0)?))),
        "may_change_run" => Ok(json!(run::may_change(word(0)?))),
        "workspace_path" => Ok(json!(run::workspace(word(0)?, word(1)?))),
        "new_run" => Ok(json!(Run::new(time(0)?))),
        "is_finished" => Ok(json!(run()?.is_finished())),
        "advance_to"
        | "complete_phase"
        | "with_plan"
        | "start_task"
        | "review_task"
        | "apply_ledger"
        | "pull_request_created"
        | "apply_pr_view" => {
            let mut run = run()?;
            match name {
                "advance_to" => run.advance(phase(1)?, time(2)?),
                "complete_phase" => run.complete(phase(1)?, time(2)?),
                "with_plan" => run.with_plan(word(1)?, &planned(2)?),
                "start_task" => run.start_task(read(at(1))?, time(2)?),
                "review_task" => run.review_task(time(1)?),
                "apply_ledger" => run.apply_ledger(word(1)?, time(2)?),
                "pull_request_created" => run.pull_request_created(word(1)?, time(2)?),
                _ => run.apply_pull_request(at(1), time(2)?),
            }
            Ok(json!(run))
        }
        "skill_event" => Ok(json!(run::skill(some()?, word(1)?, time(2)?))),
        "command_event" => {
            let mut run = some()?;
            if let Some(run) = &mut run {
                run.command(word(1)?, word(2)?, time(3)?);
            }
            Ok(json!(run))
        }
        "document_event" => {
            let document = Document {
                kind: read(at(1))?,
                path: word(2)?,
                tasks: &planned(3)?,
                is_new: at(4) == true,
            };
            Ok(json!(run::document(some()?, &document, time(5)?)))
        }
        "attach_workspace" => {
            let run = run::attach(some()?, word(1)?, at(2).as_str(), &planned(3)?, time(4)?);
            Ok(json!(run))
        }
        "schedule" => Ok(view::times(&run()?, time(1)?)),
        "render" => {
            let around = Around {
                waiting: at(2) == true,
                active_agents: at(3).as_i64().unwrap_or(0),
                frozen: at(4) == true,
            };
            Ok(view::render(&run()?, time(1)?, &around))
        }
        _ => Err(format!("The pipeline has no rule {name}.").into()),
    }
}
