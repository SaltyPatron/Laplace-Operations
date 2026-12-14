#!/usr/bin/env bash
# One-time setup for a regional one-shot publisher. No key, reader or overwrite grant.
set -euo pipefail
g=${GCLOUD_BIN:-gcloud}
project=$1 bucket=$2 region=$3
[[ $project =~ ^[a-z][a-z0-9-]+$ && $bucket =~ ^[a-z0-9][a-z0-9_-]+$ && $region =~ ^[a-z]+-[a-z]+[0-9]+$ ]]
read -r location prevention access < <("$g" storage buckets describe "gs://$bucket" --project="$project" --format='value(location,public_access_prevention,uniform_bucket_level_access)')
[[ ${location,,} == "$region" && "$prevention" == enforced && ${access,,} == true ]]
"$g" services enable cloudbuild.googleapis.com --project="$project"
id=laplace-corpus-publisher
email=$id@$project.iam.gserviceaccount.com
if ! "$g" iam service-accounts describe "$email" --project="$project" >/dev/null 2>&1; then
    "$g" iam service-accounts create "$id" --display-name='Laplace public corpus acquisition' --project="$project"
fi
member="serviceAccount:$email"
# Cloud Logging only, with no general project storage rights.
"$g" projects add-iam-policy-binding "$project" --member="$member" --role=roles/logging.logWriter --condition=None --format=none
"$g" storage buckets add-iam-policy-binding "gs://$bucket" --member="$member" --role=roles/storage.objectCreator \
    --condition="title=LaplaceCorpusCreate,expression=resource.name.startsWith('projects/_/buckets/$bucket/objects/corpus/releases/')" --format=none
