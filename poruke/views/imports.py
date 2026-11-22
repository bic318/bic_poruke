from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _

from ..forms import ImportUploadForm
from ..models import ContactList, ImportJob
from ..permissions import require_admin
from ..services import importer

MAX_BYTES = 10 * 1024 * 1024


@login_required
def import_upload(request):
    require_admin(request.user)
    form = ImportUploadForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        f = form.cleaned_data["file"]
        if f.size > MAX_BYTES:
            form.add_error("file", _("That file is over 10 MB."))
        else:
            data = f.read()
            try:
                headers, rows = importer.read_table(data, f.name)
            except importer.ImportError_ as exc:
                form.add_error("file", str(exc))
            else:
                job = ImportJob.objects.create(file_name=f.name, data=data, headers=headers,
                                               mapping=importer.guess_mapping(headers),
                                               options={"default_source": "Textedly subscriber"
                                                        if "textedly" in f.name.lower() else ""},
                                               created_by=request.user)
                return redirect("import_map", pk=job.pk)
    recent = ImportJob.objects.filter(status=ImportJob.Status.DONE)[:10]
    return render(request, "poruke/import_upload.html", {"form": form, "recent": recent, "nav": "import"})


@login_required
def import_map(request, pk):
    require_admin(request.user)
    job = get_object_or_404(ImportJob, pk=pk)
    if job.status == ImportJob.Status.DONE:
        return redirect("import_done", pk=pk)
    headers, rows = importer.read_table(job.data, job.file_name)
    result, error = None, None
    if request.method == "POST":
        job.mapping = {h: request.POST.get(f"map_{i}", "") for i, h in enumerate(headers)}
        job.options = {"default_source": request.POST.get("default_source", "").strip(),
                       "target_list": request.POST.get("target_list") or None}
        job.save(update_fields=["mapping", "options"])
        try:
            if request.POST.get("action") == "import":
                importer.analyze(job, commit=True, user=request.user)
                messages.success(request, _("Import finished."))
                return redirect("import_done", pk=pk)
            result = importer.analyze(job)
        except importer.ImportError_ as exc:
            error = str(exc)
    columns = []
    for i, h in enumerate(headers):
        example = next((r.get(h) for r in rows if r.get(h)), "")
        columns.append({"i": i, "header": h, "example": example, "field": job.mapping.get(h, "")})
    ctx = {"job": job, "columns": columns, "fields": importer.FIELDS, "rows": len(rows), "result": result,
           "error": error, "lists": ContactList.objects.filter(is_active=True), "nav": "import",
           "opts": job.options or {}}
    return render(request, "poruke/import_map.html", ctx)


@login_required
def import_done(request, pk):
    require_admin(request.user)
    job = get_object_or_404(ImportJob, pk=pk)
    return render(request, "poruke/import_done.html", {"job": job, "result": job.result, "nav": "import"})
