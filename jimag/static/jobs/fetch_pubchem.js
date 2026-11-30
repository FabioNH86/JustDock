// Fetch a compound from PubChem (through the fetch_pubchem view) and use it
// as the ligand file. The downloaded SDF is put into the upload form's file
// input, so job submission works the same as for an uploaded file.
function fetchFromPubchem(event) {
    if (event) event.preventDefault();

    var input = document.getElementById('pubchemQueryInput');
    var button = document.getElementById('fetchPubchemBtn');
    var fetching = document.getElementById('fetchingPubchem');
    var message = document.getElementById('fetchPubchemMessage');

    var query = input.value.trim();
    message.innerHTML = '';
    message.classList.remove('is-error');

    if (!query) {
        message.classList.add('is-error');
        message.textContent = 'Enter a PubChem CID (e.g. 2244) or a compound name (e.g. aspirin).';
        return;
    }

    button.disabled = true;
    fetching.style.display = 'flex';

    fetch('/fetch_pubchem/?query=' + encodeURIComponent(query), {
        headers: { 'X-Requested-With': 'XMLHttpRequest' },
    })
    .then(response => response.json())
    .then(data => {
        fetching.style.display = 'none';
        button.disabled = false;

        if (data.status !== 'success') {
            message.classList.add('is-error');
            message.textContent = data.message || 'The compound could not be fetched.';
            return;
        }

        // Put the downloaded file into the upload form
        var file = new File([data.content], data.filename, { type: 'chemical/x-mdl-sdfile' });
        var transfer = new DataTransfer();
        transfer.items.add(file);
        document.getElementById('id_ligand_file').files = transfer.files;
        // ligand_name is limited to 50 characters in the model
        document.getElementById('id_ligand_name').value = data.name.slice(0, 50);

        message.textContent = 'Downloaded ' + data.filename + ' (CID ' + data.cid + ').';

        // Same processing as an uploaded file (submit_ligand_form.js)
        submitLigandForm();
    })
    .catch(error => {
        fetching.style.display = 'none';
        button.disabled = false;
        message.classList.add('is-error');
        message.textContent = 'Could not reach the server. Please try again.';
        console.error('Error:', error);
    });
}
