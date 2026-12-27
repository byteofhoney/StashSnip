import re
from datetime import datetime, UTC
from math import ceil
from flask import Response

from bson import ObjectId
from flask import Blueprint, render_template, request, redirect, url_for, flash

from app.db import snippets_collection
from app.forms import SnippetForm
from app.models import make_snippet
from app.utils import parse_tags

main = Blueprint("main", __name__)
PAGE_SIZE = 12


@main.route("/")
def index():
    query = request.args.get("q", "")
    tag = request.args.get("tag", "")
    language = request.args.get("language", "")
    page = request.args.get("page", 1, type=int)
    page = max(page, 1)

    filters = {}
    filters["deleted"] = {"$ne": True}

    if query:
        escaped_query = re.escape(query)
        filters["$or"] = [
            {"title": {"$regex": escaped_query, "$options": "i"}},
            {"description": {"$regex": escaped_query, "$options": "i"}},
            {"code": {"$regex": escaped_query, "$options": "i"}},
        ]
    if tag:
        filters["tags"] = tag
    if language:
        filters["language"] = language

    total_snippets = snippets_collection.count_documents(filters)
    total_pages = ceil(total_snippets / PAGE_SIZE) if total_snippets else 0

    if total_pages and page > total_pages:
        page = total_pages

    snippets = list(
        snippets_collection.find(filters)
        .sort("created_at", -1)
        .skip((page - 1) * PAGE_SIZE)
        .limit(PAGE_SIZE)
    )

    languages = snippets_collection.distinct("language")
    pagination_params = {
        key: value
        for key, value in {
            "q": query,
            "tag": tag,
            "language": language,
        }.items()
        if value
    }

    return render_template(
        "index.html",
        snippets=snippets,
        total_snippets=total_snippets,
        query=query,
        tag=tag,
        language=language,
        languages=languages,
        page=page,
        total_pages=total_pages,
        pagination_params=pagination_params,
    )


@main.route("/add", methods=["GET", "POST"])
def add_snippet():
    form = SnippetForm()
    if form.validate_on_submit():
        tags = parse_tags(form.tags.data)
        snippet = make_snippet(
            title=form.title.data,
            language=form.language.data,
            code=form.code.data,
            description=form.description.data,
            tags=tags,
        )

        existing = snippets_collection.find_one({
            "code": form.code.data,
            "deleted": {"$ne": True}
        })

        snippets_collection.insert_one(snippet)

        if existing:
            existing_url = url_for("main.view_snippet", id=existing["_id"])
            flash(
                f'Snip saved! Note: you already have a snippet with identical code — '
                f'<a href="{existing_url}">view it here</a>.',
                "success"
            )
        else:
            flash("Snip saved successfully!", "success")

        return redirect(url_for("main.index"))
    return render_template("add.html", form=form)


@main.route("/snippet/<id>")
def view_snippet(id):
    snippet = snippets_collection.find_one({"_id": ObjectId(id), "deleted": {"$ne": True}})
    if not snippet:
        return render_template("404.html"), 404
    return render_template("snippet.html", snippet=snippet)

@main.route("/delete/<id>", methods=["POST"])
def delete_snippet(id):
    snippet = snippets_collection.find_one({"_id": ObjectId(id), "deleted": {"$ne": True}})
    if not snippet:
        return render_template("404.html"), 404
    snippets_collection.update_one(
        {"_id": ObjectId(id)},
        {"$set": {"deleted": True, "deleted_at": datetime.now(UTC)}}
    )
    undo_url = url_for("main.restore_snippet", id=id)
    flash(
        f'Snip deleted. '
        f'<form action="{undo_url}" method="POST" class="undo-form">'
        f'<button type="submit" class="undo-link">Undo</button>'
        f'</form>',
        "success"
    )
    return redirect(url_for("main.index"))


@main.route("/trash")
def trash():
    snippets = list(
        snippets_collection.find({"deleted": True}).sort("deleted_at", -1)
    )
    return render_template("trash.html", snippets=snippets)


@main.route("/trash/<id>/delete", methods=["GET", "POST"])
def delete_trashed_snippet(id):
    if not ObjectId.is_valid(id):
        return render_template("404.html"), 404
    filters = {"_id": ObjectId(id), "deleted": True}
    snippet = snippets_collection.find_one(filters)
    if not snippet:
        return render_template("404.html"), 404
    if request.method == "POST":
        result = snippets_collection.delete_one(filters)
        if not result.deleted_count:
            return render_template("404.html"), 404
        flash("Snip permanently deleted.", "success")
        return redirect(url_for("main.trash"))
    return render_template("confirm_trash_delete.html", snippet=snippet)


@main.route("/restore/<id>", methods=["POST"])
def restore_snippet(id):
    snippets_collection.update_one(
        {"_id": ObjectId(id)},
        {"$set": {"deleted": False}, "$unset": {"deleted_at": ""}}
    )
    flash("Snip restored.", "success")
    return redirect(url_for("main.index"))

@main.route("/edit/<id>", methods=["GET", "POST"])
def edit_snippet(id):
    snippet = snippets_collection.find_one({"_id": ObjectId(id), "deleted": {"$ne": True}})
    if not snippet:
        return render_template("404.html"), 404

    form = SnippetForm()

    if form.validate_on_submit():
        tags = parse_tags(form.tags.data)
        snippets_collection.update_one(
            {"_id": ObjectId(id)},
            {
                "$set": {
                    "title": form.title.data,
                    "language": form.language.data,
                    "code": form.code.data,
                    "description": form.description.data,
                    "tags": tags,
                    "updated_at": datetime.now(UTC),
                }
            },
        )
        flash("Snip updated!", "success")
        return redirect(url_for("main.view_snippet", id=id))

    # Pre-fill form with existing data
    form.title.data = snippet["title"]
    form.language.data = snippet["language"]
    form.code.data = snippet["code"]
    form.description.data = snippet.get("description", "")
    form.tags.data = ", ".join(snippet.get("tags", []))

    return render_template("edit.html", form=form, snippet=snippet)


@main.route("/stats")
def stats():
    total_snippets = snippets_collection.count_documents({})

    oldest_snippet = next(iter(snippets_collection.find({"created_at": {"$exists": True}}).sort("created_at", 1).limit(1)), None)
    newest_snippet = next(iter(snippets_collection.find({"created_at": {"$exists": True}}).sort("created_at", -1).limit(1)), None)

    lang_pipeline = [
        {"$match": {"language": {"$exists": True, "$nin": [None, ""]}}},
        {"$group": {"_id": "$language", "count": {"$sum": 1}}},
        {"$sort": {"count": -1}},
    ]
    tag_pipeline = [
        {"$match": {"tags": {"$exists": True, "$ne": []}}},
        {"$unwind": "$tags"},
        {"$match": {"tags": {"$nin": [None, ""]}}},
        {"$group": {"_id": "$tags", "count": {"$sum": 1}}},
        {"$sort": {"count": -1}},
        {"$limit": 10},
    ]

    try:
        languages_stats = list(snippets_collection.aggregate(lang_pipeline))
        tags_stats = list(snippets_collection.aggregate(tag_pipeline))
    except AttributeError:
        lang_counts = {}
        tag_counts = {}
        for doc in getattr(snippets_collection, "documents", []):
            lang = doc.get("language")
            if lang:
                lang_counts[lang] = lang_counts.get(lang, 0) + 1
            
            tags = doc.get("tags", [])
            if isinstance(tags, list):
                for t in tags:
                    if t:
                        tag_counts[t] = tag_counts.get(t, 0) + 1
                        
        languages_stats = [
            {"_id": k, "count": v}
            for k, v in sorted(lang_counts.items(), key=lambda x: x[1], reverse=True)
        ]
        tags_stats = [
            {"_id": k, "count": v}
            for k, v in sorted(tag_counts.items(), key=lambda x: x[1], reverse=True)[:10]
        ]

    return render_template(
        "stats.html",
        total_snippets=total_snippets,
        languages_stats=languages_stats,
        tags_stats=tags_stats,
        oldest_snippet=oldest_snippet,
        newest_snippet=newest_snippet,
    )


def build_markdown_export(snippets):
    if not snippets:
        return "# StashSnip Export\n\nNo snippets found.\n"

    lines = ["# StashSnip Export\n"]
    for snippet in snippets:
        lines.append(f"## {snippet['title']}\n")
        lines.append(f"**Language:** {snippet['language']}")
        tags = snippet.get('tags', [])
        if tags:
            lines.append(f" | **Tags:** {', '.join(tags)}")
        lines.append("\n")
        description = snippet.get('description', '')
        if description:
            lines.append(f"{description}\n")
        lines.append(f"```{snippet['language']}")
        lines.append(snippet['code'])
        lines.append("```\n")
        lines.append("---\n")

    return "\n".join(lines)


@main.route("/export/markdown")
def export_markdown():
    snippets = list(
        snippets_collection.find({"deleted": {"$ne": True}}).sort("created_at", -1)
    )
    markdown_content = build_markdown_export(snippets)

    return Response(
        markdown_content,
        mimetype="text/markdown",
        headers={"Content-Disposition": "attachment; filename=stashsnip_export.md"}
    )
