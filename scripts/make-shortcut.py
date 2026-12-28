"""Generates the 'Halftune Playlist.shortcut' file using Python 3.9+ stdlib plistlib only.

Usage: python3 scripts/make-shortcut.py OUTPUT.shortcut
"""

import plistlib
import sys
import uuid
from pathlib import Path


def uid():
    return str(uuid.uuid4()).upper()


def attach(value):
    return {"Value": value, "WFSerializationType": "WFTextTokenAttachment"}


def out(action_id, name):
    return {"OutputUUID": action_id, "OutputName": name, "Type": "ActionOutput"}


def var(name):
    return {"VariableName": name, "Type": "Variable"}


def token_string(parts):
    text = ""
    attachments = {}
    for part in parts:
        if isinstance(part, str):
            text += part
        else:
            attachments[f"{{{len(text)}, 1}}"] = part
            text += "\ufffc"
    return {
        "Value": {"attachmentsByRange": attachments, "string": text},
        "WFSerializationType": "WFTextTokenString",
    }


def action(identifier, **params):
    return {"WFWorkflowActionIdentifier": identifier, "WFWorkflowActionParameters": params}


def dict_item(key, value_ref, item_type=0):
    return {
        "WFItemType": item_type,
        "WFKey": token_string([key]),
        "WFValue": token_string([value_ref]),
    }


def build_shortcut():
    actions = []

    # 1. Parse input JSON {name, songs}
    dict_id = uid()
    actions.append(action(
        "is.workflow.actions.detect.dictionary",
        UUID=dict_id,
        WFInput=attach({"Type": "ExtensionInput"}),
    ))

    name_id = uid()
    actions.append(action(
        "is.workflow.actions.getvalueforkey",
        UUID=name_id,
        WFDictionaryKey="name",
        WFInput=attach(out(dict_id, "Dictionary")),
    ))

    songs_id = uid()
    actions.append(action(
        "is.workflow.actions.getvalueforkey",
        UUID=songs_id,
        WFDictionaryKey="songs",
        WFInput=attach(out(dict_id, "Dictionary")),
    ))

    # 2. Loop over each song
    outer_loop = uid()
    actions.append(action(
        "is.workflow.actions.repeat.each",
        GroupingIdentifier=outer_loop,
        WFControlFlowMode=0,
        WFInput=attach(out(songs_id, "Dictionary Value")),
    ))

    # Reset Picked for this song
    nothing_id = uid()
    actions.append(action("is.workflow.actions.nothing", UUID=nothing_id))
    actions.append(action(
        "is.workflow.actions.setvariable",
        WFVariableName="Picked",
        WFInput=attach(out(nothing_id, "Nothing")),
    ))

    title_id = uid()
    actions.append(action(
        "is.workflow.actions.getvalueforkey",
        UUID=title_id,
        WFDictionaryKey="title",
        WFInput=attach(var("Repeat Item")),
    ))

    artist_id = uid()
    actions.append(action(
        "is.workflow.actions.getvalueforkey",
        UUID=artist_id,
        WFDictionaryKey="artist",
        WFInput=attach(var("Repeat Item")),
    ))

    apple_id_uid = uid()
    actions.append(action(
        "is.workflow.actions.getvalueforkey",
        UUID=apple_id_uid,
        WFDictionaryKey="apple_id",
        WFInput=attach(var("Repeat Item")),
    ))

    # Search iTunes Store (Entity: Song, Limit: 5)
    search_id = uid()
    actions.append(action(
        "is.workflow.actions.searchitunes",
        UUID=search_id,
        WFEntity="Song",
        WFItemLimit=5,
        WFSearchTerm=token_string([out(artist_id, "Dictionary Value"), " ", out(title_id, "Dictionary Value")]),
    ))

    # 2a. Match exact Store ID == apple_id if apple_id is present
    has_id_cond = uid()
    actions.append(action(
        "is.workflow.actions.conditional",
        GroupingIdentifier=has_id_cond,
        WFControlFlowMode=0,
        WFCondition=100,  # Has Any Value
        WFInput={"Type": "Variable", "Variable": attach(out(apple_id_uid, "Dictionary Value"))},
    ))

    id_loop = uid()
    actions.append(action(
        "is.workflow.actions.repeat.each",
        GroupingIdentifier=id_loop,
        WFControlFlowMode=0,
        WFInput=attach(out(search_id, "iTunes Products")),
    ))

    store_id_uid = uid()
    actions.append(action(
        "is.workflow.actions.properties.itunesstore",
        UUID=store_id_uid,
        WFContentItemPropertyName="Store ID",
        WFInput=attach(var("Repeat Item")),
    ))

    id_match_cond = uid()
    actions.append(action(
        "is.workflow.actions.conditional",
        GroupingIdentifier=id_match_cond,
        WFControlFlowMode=0,
        WFCondition=4,  # Equals
        WFConditionalActionString=token_string([out(apple_id_uid, "Dictionary Value")]),
        WFInput={"Type": "Variable", "Variable": attach(out(store_id_uid, "Store ID"))},
    ))
    actions.append(action(
        "is.workflow.actions.setvariable",
        WFVariableName="Picked",
        WFInput=attach(var("Repeat Item")),
    ))
    actions.append(action(
        "is.workflow.actions.conditional",
        GroupingIdentifier=id_match_cond,
        WFControlFlowMode=2,
    ))
    actions.append(action(
        "is.workflow.actions.repeat.each",
        GroupingIdentifier=id_loop,
        WFControlFlowMode=2,
    ))
    actions.append(action(
        "is.workflow.actions.conditional",
        GroupingIdentifier=has_id_cond,
        WFControlFlowMode=2,
    ))

    # 2b. Fallback: title + artist match if Picked is still empty
    no_picked_cond = uid()
    actions.append(action(
        "is.workflow.actions.conditional",
        GroupingIdentifier=no_picked_cond,
        WFControlFlowMode=0,
        WFCondition=101,  # Does Not Have Any Value
        WFInput={"Type": "Variable", "Variable": attach(var("Picked"))},
    ))

    fallback_loop = uid()
    actions.append(action(
        "is.workflow.actions.repeat.each",
        GroupingIdentifier=fallback_loop,
        WFControlFlowMode=0,
        WFInput=attach(out(search_id, "iTunes Products")),
    ))

    still_empty_cond = uid()
    actions.append(action(
        "is.workflow.actions.conditional",
        GroupingIdentifier=still_empty_cond,
        WFControlFlowMode=0,
        WFCondition=101,  # Does Not Have Any Value
        WFInput={"Type": "Variable", "Variable": attach(var("Picked"))},
    ))

    item_name_uid = uid()
    actions.append(action(
        "is.workflow.actions.properties.itunesstore",
        UUID=item_name_uid,
        WFContentItemPropertyName="Name",
        WFInput=attach(var("Repeat Item")),
    ))

    item_artist_uid = uid()
    actions.append(action(
        "is.workflow.actions.properties.itunesstore",
        UUID=item_artist_uid,
        WFContentItemPropertyName="Artist",
        WFInput=attach(var("Repeat Item")),
    ))

    title_cond = uid()
    actions.append(action(
        "is.workflow.actions.conditional",
        GroupingIdentifier=title_cond,
        WFControlFlowMode=0,
        WFCondition=99,  # Contains
        WFConditionalActionString=token_string([out(title_id, "Dictionary Value")]),
        WFInput={"Type": "Variable", "Variable": attach(out(item_name_uid, "Name"))},
    ))

    artist_cond = uid()
    actions.append(action(
        "is.workflow.actions.conditional",
        GroupingIdentifier=artist_cond,
        WFControlFlowMode=0,
        WFCondition=99,  # Contains
        WFConditionalActionString=token_string([out(artist_id, "Dictionary Value")]),
        WFInput={"Type": "Variable", "Variable": attach(out(item_artist_uid, "Artist"))},
    ))
    actions.append(action(
        "is.workflow.actions.setvariable",
        WFVariableName="Picked",
        WFInput=attach(var("Repeat Item")),
    ))
    actions.append(action(
        "is.workflow.actions.conditional",
        GroupingIdentifier=artist_cond,
        WFControlFlowMode=2,
    ))
    actions.append(action(
        "is.workflow.actions.conditional",
        GroupingIdentifier=title_cond,
        WFControlFlowMode=2,
    ))
    actions.append(action(
        "is.workflow.actions.conditional",
        GroupingIdentifier=still_empty_cond,
        WFControlFlowMode=2,
    ))
    actions.append(action(
        "is.workflow.actions.repeat.each",
        GroupingIdentifier=fallback_loop,
        WFControlFlowMode=2,
    ))
    actions.append(action(
        "is.workflow.actions.conditional",
        GroupingIdentifier=no_picked_cond,
        WFControlFlowMode=2,
    ))

    # 2c. Append to Matched or Skipped
    record_cond = uid()
    actions.append(action(
        "is.workflow.actions.conditional",
        GroupingIdentifier=record_cond,
        WFControlFlowMode=0,
        WFCondition=100,  # Has Any Value
        WFInput={"Type": "Variable", "Variable": attach(var("Picked"))},
    ))
    actions.append(action(
        "is.workflow.actions.appendvariable",
        WFVariableName="Matched",
        WFInput=attach(var("Picked")),
    ))
    actions.append(action(
        "is.workflow.actions.conditional",
        GroupingIdentifier=record_cond,
        WFControlFlowMode=1,  # Otherwise
    ))
    actions.append(action(
        "is.workflow.actions.appendvariable",
        WFVariableName="Skipped",
        WFInput=attach(out(title_id, "Dictionary Value")),
    ))
    actions.append(action(
        "is.workflow.actions.conditional",
        GroupingIdentifier=record_cond,
        WFControlFlowMode=2,
    ))

    # End outer loop
    actions.append(action(
        "is.workflow.actions.repeat.each",
        GroupingIdentifier=outer_loop,
        WFControlFlowMode=2,
    ))

    # 3. Count Matched and Skipped
    added_count_id = uid()
    actions.append(action(
        "is.workflow.actions.count",
        UUID=added_count_id,
        WFCountType="Items",
        Input=attach(var("Matched")),
    ))

    skipped_count_id = uid()
    actions.append(action(
        "is.workflow.actions.count",
        UUID=skipped_count_id,
        WFCountType="Items",
        Input=attach(var("Skipped")),
    ))

    # 4. Only create playlist if added > 0
    create_cond = uid()
    actions.append(action(
        "is.workflow.actions.conditional",
        GroupingIdentifier=create_cond,
        WFControlFlowMode=0,
        WFCondition=2,  # Is Greater Than
        WFNumberValue="0",
        WFInput={"Type": "Variable", "Variable": attach(out(added_count_id, "Count"))},
    ))

    playlist_id = uid()
    actions.append(action(
        "is.workflow.actions.createplaylist",
        UUID=playlist_id,
        WFPlaylistName=token_string([out(name_id, "Dictionary Value")]),
    ))
    actions.append(action(
        "is.workflow.actions.delay",
        WFDelayTime=1,
    ))
    actions.append(action(
        "is.workflow.actions.addtoplaylist",
        WFPlaylistName=token_string([out(name_id, "Dictionary Value")]),
        WFInput=attach(var("Matched")),
    ))
    actions.append(action(
        "is.workflow.actions.conditional",
        GroupingIdentifier=create_cond,
        WFControlFlowMode=2,
    ))

    # 5. Return JSON summary {added, skipped, name}
    summary_id = uid()
    actions.append(action(
        "is.workflow.actions.dictionary",
        UUID=summary_id,
        WFItems={
            "Value": {
                "WFDictionaryFieldValueItems": [
                    dict_item("added", out(added_count_id, "Count"), item_type=3),
                    dict_item("skipped", out(skipped_count_id, "Count"), item_type=3),
                    dict_item("name", out(name_id, "Dictionary Value"), item_type=0),
                ]
            },
            "WFSerializationType": "WFDictionaryFieldValue",
        },
    ))

    return {
        "WFWorkflowMinimumClientVersionString": "900",
        "WFWorkflowMinimumClientVersion": 900,
        "WFWorkflowClientVersion": "2605.0.5",
        "WFWorkflowIcon": {
            "WFWorkflowIconStartColor": 4282601983,
            "WFWorkflowIconGlyphNumber": 59746,
        },
        "WFWorkflowImportQuestions": [],
        "WFWorkflowInputContentItemClasses": ["WFStringContentItem", "WFGenericFileContentItem"],
        "WFWorkflowOutputContentItemClasses": ["WFStringContentItem"],
        "WFWorkflowTypes": [],
        "WFWorkflowHasShortcutInputVariables": True,
        "WFWorkflowActions": actions,
    }


def main():
    if len(sys.argv) != 2:
        sys.exit("Usage: make-shortcut.py OUTPUT.shortcut")
    target = Path(sys.argv[1])
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("wb") as handle:
        plistlib.dump(build_shortcut(), handle, fmt=plistlib.FMT_BINARY)


if __name__ == "__main__":
    main()
