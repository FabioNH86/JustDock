from django.shortcuts import render, redirect
from django.http import JsonResponse, HttpResponse
from .models import Job, Docking, Profile
from rq.job import Job as rqJob
from django_rq import get_queue
from .tasks import run_docking_script, analyze_protein, analyze_ligand, process_pockets
from django.urls import reverse
from rq.exceptions import NoSuchJobError
import os
import re
import json
import subprocess
import urllib.request
import urllib.error
import urllib.parse

from .forms import ProteinForm, LigandForm, DockingForm


# Create your views here.
def process_protein(request):
    # currently the processing is being handled by the store functions
    if request.method == "POST" and 'protein_file' in request.FILES:
        # TODO: we should get rid of the first check in
        # store_protein and store_ligand
        # checks and extra functionality
        protein_file = request.FILES['protein_file']
        analyze_protein.delay(protein_file)

        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse(
                {'status': 'success',
                 'protein_file': protein_file.read().decode()})
        else:
            return render(request, 'jobs.html')  # process the job


PDB_ID_RE = re.compile(r'^[0-9][A-Za-z0-9]{3}$')
RCSB_DOWNLOAD_URL = 'https://files.rcsb.org/download/{}.pdb'


def fetch_pdb(request):
    """Download a structure from the RCSB PDB and return it as text.

    The browser puts the returned text into the protein file input, so the
    rest of the job flow works the same as for an uploaded file.
    """
    if not request.user.is_authenticated:
        return JsonResponse({'status': 'error',
                             'message': 'Please log in first.'}, status=401)

    pdb_id = request.GET.get('pdb_id', '').strip().upper()
    if not PDB_ID_RE.match(pdb_id):
        return JsonResponse(
            {'status': 'error',
             'message': 'A PDB ID has 4 characters and starts with a digit, e.g. 1HSG.'},
            status=400)

    url = RCSB_DOWNLOAD_URL.format(pdb_id)
    try:
        req = urllib.request.Request(url, headers={'User-Agent': 'JustDock'})
        with urllib.request.urlopen(req, timeout=30) as response:
            content = response.read().decode('utf-8', errors='replace')
    except urllib.error.HTTPError as e:
        if e.code == 404:
            message = (f'{pdb_id} was not found as a PDB-format file. It may not exist, '
                       'or it may be a large structure only available as mmCIF.')
            return JsonResponse({'status': 'error', 'message': message}, status=404)
        return JsonResponse({'status': 'error',
                             'message': f'The PDB server returned an error ({e.code}).'},
                            status=502)
    except (urllib.error.URLError, TimeoutError) as e:
        print(f"fetch_pdb: could not reach RCSB: {e}", flush=True)
        return JsonResponse({'status': 'error',
                             'message': 'Could not reach the PDB server. Please try again later.'},
                            status=502)

    if 'ATOM' not in content and 'HETATM' not in content:
        return JsonResponse({'status': 'error',
                             'message': f'The file downloaded for {pdb_id} has no atoms.'},
                            status=502)

    return JsonResponse({'status': 'success',
                         'pdb_id': pdb_id,
                         'filename': f'{pdb_id}.pdb',
                         'content': content})


PUBCHEM_REST_URL = 'https://pubchem.ncbi.nlm.nih.gov/rest/pug/compound'
PUBCHEM_NAME_MAX_LENGTH = 200


def _pubchem_get(path):
    """GET a PubChem PUG REST path and return the body as text."""
    req = urllib.request.Request(f'{PUBCHEM_REST_URL}/{path}',
                                 headers={'User-Agent': 'JustDock'})
    with urllib.request.urlopen(req, timeout=30) as response:
        return response.read().decode('utf-8', errors='replace')


def fetch_pubchem(request):
    """Download a compound from PubChem as SDF, by CID or by name.

    The 3D conformer is used when PubChem has one, otherwise the 2D record
    (ligand.sh generates 3D coordinates with Open Babel either way).
    """
    if not request.user.is_authenticated:
        return JsonResponse({'status': 'error',
                             'message': 'Please log in first.'}, status=401)

    query = request.GET.get('query', '').strip()
    if not query or len(query) > PUBCHEM_NAME_MAX_LENGTH:
        return JsonResponse({'status': 'error',
                             'message': 'Enter a PubChem CID (e.g. 2244) or a compound name (e.g. aspirin).'},
                            status=400)

    try:
        if query.isdigit():
            cid = query
        else:
            # Resolve the name to a CID (the first match is the best one)
            name = urllib.parse.quote(query, safe='')
            try:
                data = json.loads(_pubchem_get(f'name/{name}/cids/JSON'))
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    return JsonResponse({'status': 'error',
                                         'message': f'No PubChem compound matches "{query}".'},
                                        status=404)
                raise
            cids = data.get('IdentifierList', {}).get('CID', [])
            if not cids:
                return JsonResponse({'status': 'error',
                                     'message': f'No PubChem compound matches "{query}".'},
                                    status=404)
            cid = str(cids[0])

        try:
            content = _pubchem_get(f'cid/{cid}/SDF?record_type=3d')
        except urllib.error.HTTPError as e:
            # 404: no 3D conformer; 400: invalid CID (reported by the 2D request)
            if e.code not in (400, 404):
                raise
            try:
                content = _pubchem_get(f'cid/{cid}/SDF')
            except urllib.error.HTTPError as e2:
                if e2.code in (400, 404):
                    return JsonResponse({'status': 'error',
                                         'message': f'PubChem has no compound with CID {cid}.'},
                                        status=404)
                raise
    except urllib.error.HTTPError as e:
        return JsonResponse({'status': 'error',
                             'message': f'The PubChem server returned an error ({e.code}).'},
                            status=502)
    except (urllib.error.URLError, TimeoutError, ValueError) as e:
        print(f"fetch_pubchem: request failed: {e}", flush=True)
        return JsonResponse({'status': 'error',
                             'message': 'Could not reach PubChem. Please try again later.'},
                            status=502)

    if 'M  END' not in content:
        return JsonResponse({'status': 'error',
                             'message': f'The file downloaded for CID {cid} is not a valid SDF.'},
                            status=502)

    return JsonResponse({'status': 'success',
                         'cid': cid,
                         'name': query if not query.isdigit() else f'CID_{cid}',
                         'filename': f'CID_{cid}.sdf',
                         'content': content})


def process_ligand(request):
    if request.method == "POST":
        if 'ligand_file' in request.FILES:
            ligand_file = request.FILES['ligand_file']
            analyze_ligand.delay(ligand_file)

            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return JsonResponse(
                    {'status': 'success',
                     'ligand_file': ligand_file.read().decode()})
            else:
                return render(request, 'jobs.html')  # process the job
    elif request.method == "GET":
        ligand_form = LigandForm()
        return render(request, 'jobs.html')


def load_pockets(request):
    chains = request.POST.get('chainString')
    protein_file = request.FILES['protein_file']
    pockets_job = process_pockets.delay(protein_file, chains)
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return JsonResponse({'job_id': pockets_job.id})


def retrieve_pockets(request, job_id):
    queue = get_queue('default')
    # job_id = request.GET.get("job_id")
    job = rqJob.fetch(job_id, connection=queue.connection)

    if job:
        if job.is_finished:
            pockets_filename, clean_protein_filename = job.result
            with open(pockets_filename, "r") as file:
                pockets_file_content = file.read()
            return JsonResponse({'pockets_file_content': pockets_file_content,
                                 'pockets_filename': pockets_filename,
                                 'clean_protein_filename': clean_protein_filename})
        else:
            return JsonResponse({'status': 'pending'})
    else: 
        return JsonResponse({'error': 'Invalid job ID'})


def jobs(request):
    if request.method == 'POST':  # prepare the model instances and run job
        post_type = request.POST.get('type')
        if post_type == 'process_protein':
            process_protein(request)
        elif post_type == 'process_ligand':
            print('process_ligand')
        # elif post_type == 'load_pockets':
        #    print('load_pockets')

        # elif post_type == 'run_job':
        elif post_type == 'run_job':
            settings = {'exhaustiveness': request.POST.get('exhaustiveness'),
                        'num_modes': request.POST.get('modes'),
                        'num_runs': request.POST.get('runs'),
                        'chains': request.POST.get('chainString'),
                        'pockets': json.loads(request.POST.get('pockets')),
                        'preproc_done': request.POST.get('preprocDone')}
            if settings['preproc_done']:
                settings.update({'pockets_filename': request.POST.get('pocketsFilename'),
                                 'clean_protein_filename': request.POST.get('cleanProteinFilename')})
            docking_form = DockingForm(request.POST, request.FILES)
            #THIS IS IMPORTANT. DOES HAVING TWO IDENTICAL CSRF TOKENS PROVOKE THE DOUBLE SUBMISSION?
            print("POST: ", request.POST)

            job = init_job(request)
            store_protein(request, job)
            store_ligand(request, job)
            request.meta_data = {
                'processed': True
            }
            request.session['job_metadata'] = [request.user.id,
                                               job.id, settings]
            return redirect(reverse('run_docking'))                  # RUN!
    else:
        # render the jobs application
        if request.user.is_authenticated:
            docking_form = DockingForm()
            return render(request, 'jobs.html', {
                'docking_form': docking_form
            })
        else:
            return redirect('login')


def init_job(request):
    # Create and link a new Job instance
    job = Job.objects.create(
        job_type='docking',
        user=request.user,
    )
    job.job_name = f"job_{job.id}"
    job.save()

    profile, _ = Profile.objects.get_or_create(user=request.user)
    profile.latest_job = job.id
    profile.save()

    """
    docking = Docking.objects.create(
        user=request.user,
        job=job,
    )
    """
    return job


def store_protein(request, job):
    # if 'protein_file' in request.FILES:  # will this still be necessary?
    protein_file = request.FILES['protein_file']
    protein_form = ProteinForm(request.POST, request.FILES)
    if protein_form.is_valid():
        protein = protein_form.save(commit=False)
        protein.user = request.user
        protein.job = job
        file_ext = os.path.splitext(protein.protein_file.name)[1]
        protein.protein_file.name = f'receptor{file_ext}'
        protein.save()


def store_ligand(request, job):
    if 'ligand_file' in request.FILES:
        ligand_form = LigandForm(request.POST, request.FILES)
        if ligand_form.is_valid():
            ligand = ligand_form.save(commit=False)
            ligand.user = request.user
            ligand.job = job
            file_ext = os.path.splitext(ligand.ligand_file.name)[1]
            ligand.ligand_file.name = f'ligand{file_ext}'
            ligand.save()


def rundocking(request):
    metadata = request.session.get('job_metadata')
    if not metadata:
        return redirect('home') # O a la página de carga de archivos

    user_id, job_id, settings_dict = metadata
    job_obj = Job.objects.get(id=job_id)

    # EL CANDADO: Si ya no está en 'created', es que ya se encoló
    if job_obj.status == 'created':
        job_obj.status = 'queued'
        job_obj.save()
        
        # IMPORTANTE: Pasa el ID, no el objeto completo
        rq_job = run_docking_script.delay(user_id, job_id, settings_dict)
        job_obj.rq_job_id = rq_job.id
        job_obj.save(update_fields=['rq_job_id'])
        
        # Opcional: Limpiar sesión para que el F5 no tenga metadatos
        # request.session.pop('job_metadata', None) 

    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return JsonResponse({'redirect_url': '/run-docking/'}) 
    
    return render(request, 'running.html', {'job_id': job_id})

def check_progress(request):
    job_id = request.GET.get("job_id")
    print(f'DEBUG: Check progress para Job ID: {job_id}')
    
    try:
        # 1. Intentamos obtener el estado desde nuestra base de datos (Fuente de verdad)
        django_job = Job.objects.get(pk=job_id)
    except Job.DoesNotExist:
        return JsonResponse({
            'progress': 'Job no encontrado en la base de datos',
            'log': '',
            'redirect_url': reverse('home'),
            'done': True,
            'failed': True,
        })

    # Pull RQ progress regardless of DB status
    queue = get_queue('default')
    progress_text = ''
    exc_info = ''

    if django_job.rq_job_id:
        # 2. Si sigue 'started', intentamos buscar detalles adicionales en Redis (opcional)
        try:
            rq_job = rqJob.fetch(django_job.rq_job_id, connection=queue.connection)
            # Si el script escribe en meta['progress'], lo usamos
            progress_text = rq_job.meta.get('progress', '')
            if rq_job.is_failed:
                    exc_info = rq_job.exc_info or ''
        except NoSuchJobError:
            progress_text = '(RQ job no longer in Redis)'
        except Exception as e:
            print(f"check_progress: redis fetch failed: {e}", flush=True)
    else:
        progress_text = '(no rq_job_id on this Job - enqueue path did not capture it)'

        
        # Si en la DB ya dice que terminó
    if django_job.status in ('finished', 'completed'):
        return JsonResponse({
            'progress': 'Script completed successfully',
            'log': progress_text,
            'redirect_url': reverse('results'),
            'done': True,
            'failed': False,
        })

    # Si en la DB dice que falló
    if django_job.status == 'failed':
        return JsonResponse({
            'progress': 'Script failed',
            'log': (progress_text + '\n' + exc_info).strip() or 'no output captured',
            'redirect_url': reverse('home'),
            'done': True,
            'failed': True,
        })

    return JsonResponse({
        'progress': progress_text or django_job.status,
        'log': progress_text,
        'done': False,
        'failed': False,
    })


def dummy(request):
    return render(request, 'dummy.html')
